"""The HTTP calls shared by every provider that speaks OpenAI's format."""

import asyncio
import json
import math
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import contextmanager, suppress
from typing import Any, ClassVar

import httpx

from app.providers.base import ErrorKind, ProviderError

DRAIN_SECONDS = 0.1


class OpenAIHttpAdapter:
    kind_by_status: ClassVar[dict[int, ErrorKind]] = {
        400: ErrorKind.INVALID_REQUEST,
        422: ErrorKind.INVALID_REQUEST,
        401: ErrorKind.AUTH_FAILED,
        403: ErrorKind.AUTH_FAILED,
        404: ErrorKind.MODEL_MISSING,
        413: ErrorKind.TOO_LARGE,
        429: ErrorKind.RATE_LIMITED,
    }

    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        total_timeout: float,
        api_key: str | None = None,
    ) -> None:
        self._client = client
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._total_timeout = total_timeout
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    async def chat_completion(self, body: dict[str, Any]) -> dict[str, Any]:
        with _http_errors_translated():
            # httpx limits each step. Only this limits the whole call, so a provider that
            # sends one byte now and then can't hold it open for ever.
            async with asyncio.timeout(self._total_timeout):
                response = await self._client.post(self._url, json=body, headers=self._headers)
        if not response.is_success:
            raise self._error_from(response)

        completion = _parsed(response.content)
        if error := self._error_of(completion):
            raise self._error_in_reply(error)
        if "choices" not in completion:
            raise ProviderError(
                ErrorKind.FAILED,
                "The provider's reply is not a chat completion",
                may_have_cost=True,
            )
        return completion

    async def stream_chat_completion(self, body: dict[str, Any]) -> AsyncGenerator[dict[str, Any]]:
        request = self._client.build_request("POST", self._url, json=body, headers=self._headers)
        with _http_errors_translated():
            response = await self._client.send(request, stream=True)
        try:
            with _http_errors_translated():
                if not response.is_success:
                    await response.aread()
                    raise self._error_from(response)

                events = _events(response)
                async for event in events:
                    if event == b"[DONE]":
                        await _drain(events)
                        return
                    chunk = _parsed(event)
                    if error := self._error_of(chunk):
                        raise self._error_in_reply(error)
                    yield chunk
            # Without [DONE], nobody can tell a complete reply from one that was cut off.
            raise ProviderError(
                ErrorKind.FAILED, "The provider's stream ended too early", may_have_cost=True
            )
        finally:
            await response.aclose()

    def _error_from(self, response: httpx.Response) -> ProviderError:
        kind = self.kind_by_status.get(response.status_code, ErrorKind.FAILED)
        wait = _seconds(response.headers.get("retry-after"))
        try:
            error = response.json()["error"]
            message, code = str(error["message"]), error.get("code")
        except (ValueError, KeyError, TypeError):  # not JSON, or not OpenAI's error shape
            message, code = f"The provider returned HTTP {response.status_code}", None
        return ProviderError(kind, message, code, retry_after=wait)

    def _error_of(self, reply: dict[str, Any]) -> Any:
        """The error inside a reply or a chunk whose status said 200, if there is one."""
        return reply.get("error")

    def _error_in_reply(self, error: Any) -> ProviderError:
        """The status was already 200, so some providers put the real one in the code."""
        details = error if isinstance(error, dict) else {"message": error}
        code = details.get("code")
        kind = self.kind_by_status.get(code) if type(code) is int else None
        message = str(details.get("message") or "The provider failed during the reply")
        return ProviderError(kind or ErrorKind.FAILED, message, may_have_cost=True)


@contextmanager
def _http_errors_translated() -> Iterator[None]:
    try:
        yield
    except httpx.PoolTimeout as exc:
        # All our own connections are busy. The provider was never asked.
        raise ProviderError(ErrorKind.OVERLOADED, "The gateway is too busy") from exc
    except httpx.ConnectTimeout as exc:
        raise ProviderError(ErrorKind.TIMEOUT, "The provider took too long") from exc
    except (httpx.TimeoutException, TimeoutError) as exc:
        raise ProviderError(
            ErrorKind.TIMEOUT, "The provider took too long", may_have_cost=True
        ) from exc
    except httpx.ConnectError as exc:
        raise ProviderError(ErrorKind.UNREACHABLE, "Could not reach the provider") from exc
    except httpx.RequestError as exc:  # connected, then the connection broke
        raise ProviderError(
            ErrorKind.FAILED, "The provider dropped the connection", may_have_cost=True
        ) from exc


def _parsed(content: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(content)
    except ValueError as exc:
        raise ProviderError(
            ErrorKind.FAILED, "The provider sent invalid JSON", may_have_cost=True
        ) from exc
    if not isinstance(parsed, dict):
        raise ProviderError(
            ErrorKind.FAILED, "The provider's reply is not a JSON object", may_have_cost=True
        )
    return parsed


async def _events(response: httpx.Response) -> AsyncIterator[bytes]:
    """The data of each server-sent event. Comments, which only keep the line open, are skipped.

    httpx's own aiter_lines also splits on rare characters that may appear inside a reply.
    """
    rest = b""
    data: list[bytes] = []
    async for part in response.aiter_bytes():
        *lines, rest = (rest + part).split(b"\n")
        for line in lines:
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                data.append(line.removeprefix(b"data:").strip())
            elif not line and data:  # a blank line ends the event
                yield b"\n".join(data)
                data = []
    if rest.startswith(b"data:"):  # the last line may come without a line ending
        data.append(rest.removeprefix(b"data:").strip())
    if data:
        yield b"\n".join(data)


async def _drain(events: AsyncIterator[bytes]) -> None:
    """Read to the very end, because only then can the connection be used again."""
    with suppress(TimeoutError, httpx.RequestError):
        async with asyncio.timeout(DRAIN_SECONDS):
            async for _ in events:
                pass


def _seconds(header: str | None) -> float | None:
    """Retry-After can also be a date. No provider here sends one, so that counts as unknown."""
    try:
        seconds = float(header or "")
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None
