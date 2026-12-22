from typing import Any

import httpx

from app.providers.base import ErrorKind, ProviderError

KIND_BY_STATUS = {
    400: ErrorKind.INVALID_REQUEST,
    422: ErrorKind.INVALID_REQUEST,
    401: ErrorKind.AUTH_FAILED,
    403: ErrorKind.AUTH_FAILED,
    429: ErrorKind.RATE_LIMITED,
}


class FakeAdapter:
    def __init__(self, client: httpx.AsyncClient, base_url: str) -> None:
        self._client = client
        self._url = f"{base_url.rstrip('/')}/chat/completions"

    async def chat_completion(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self._client.post(self._url, json=body)
        except httpx.TimeoutException as exc:
            raise ProviderError(ErrorKind.TIMEOUT, "The provider took too long") from exc
        except httpx.ConnectError as exc:
            raise ProviderError(ErrorKind.UNREACHABLE, "Could not reach the provider") from exc
        except httpx.RequestError as exc:  # connected, then the connection broke
            raise ProviderError(ErrorKind.FAILED, "The provider dropped the connection") from exc

        if not response.is_success:
            raise _error_from(response)

        try:
            completion = response.json()
        except ValueError as exc:
            raise ProviderError(ErrorKind.FAILED, "The provider sent invalid JSON") from exc
        if not isinstance(completion, dict) or "choices" not in completion:
            raise ProviderError(ErrorKind.FAILED, "The provider's reply is not a chat completion")
        return completion


def _error_from(response: httpx.Response) -> ProviderError:
    kind = KIND_BY_STATUS.get(response.status_code, ErrorKind.FAILED)
    try:
        error = response.json()["error"]
        return ProviderError(kind, str(error["message"]), error.get("code"))
    except (ValueError, KeyError, TypeError):  # not JSON, or not OpenAI's error shape
        return ProviderError(kind, f"The provider returned HTTP {response.status_code}")
