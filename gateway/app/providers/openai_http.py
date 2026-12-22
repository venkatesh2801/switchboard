"""The HTTP call shared by every provider that speaks OpenAI's format."""

import asyncio
import math
from typing import Any, ClassVar

import httpx

from app.providers.base import ErrorKind, ProviderError


class OpenAIHttpAdapter:
    kind_by_status: ClassVar[dict[int, ErrorKind]] = {
        400: ErrorKind.INVALID_REQUEST,
        422: ErrorKind.INVALID_REQUEST,
        401: ErrorKind.AUTH_FAILED,
        403: ErrorKind.AUTH_FAILED,
        404: ErrorKind.MODEL_MISSING,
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
        response = await self._post(body)
        if not response.is_success:
            raise self._error_from(response)

        try:
            completion = response.json()
        except ValueError as exc:
            raise ProviderError(
                ErrorKind.FAILED, "The provider sent invalid JSON", may_have_cost=True
            ) from exc
        if not isinstance(completion, dict) or "choices" not in completion:
            raise ProviderError(
                ErrorKind.FAILED,
                "The provider's reply is not a chat completion",
                may_have_cost=True,
            )
        return completion

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        try:
            # httpx limits each step. Only this limits the whole call, so a provider that
            # sends one byte now and then can't hold it open for ever.
            async with asyncio.timeout(self._total_timeout):
                return await self._client.post(self._url, json=body, headers=self._headers)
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

    def _error_from(self, response: httpx.Response) -> ProviderError:
        kind = self.kind_by_status.get(response.status_code, ErrorKind.FAILED)
        wait = _seconds(response.headers.get("retry-after"))
        try:
            error = response.json()["error"]
            message, code = str(error["message"]), error.get("code")
        except (ValueError, KeyError, TypeError):  # not JSON, or not OpenAI's error shape
            message, code = f"The provider returned HTTP {response.status_code}", None
        return ProviderError(kind, message, code, retry_after=wait)


def _seconds(header: str | None) -> float | None:
    """Retry-After can also be a date. No provider here sends one, so that counts as unknown."""
    try:
        seconds = float(header or "")
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None
