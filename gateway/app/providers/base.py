from collections.abc import AsyncGenerator
from enum import StrEnum
from typing import Any, Protocol


class ErrorKind(StrEnum):
    INVALID_REQUEST = "invalid_request"  # the provider rejected what the client sent
    TOO_LARGE = "too_large"  # more text than this provider takes, but another one may take more
    AUTH_FAILED = "auth_failed"  # the provider rejected our key, not the client's
    MODEL_MISSING = "model_missing"  # the provider doesn't know the model we asked for
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    UNREACHABLE = "unreachable"  # no connection was made
    OVERLOADED = "overloaded"  # the gateway had no free connection; the provider was not asked
    PAUSED = "paused"  # it failed too often lately, so the gateway did not ask it
    FAILED = "failed"  # any other failure, including a reply we can't use


class ProviderError(Exception):
    """The only exception an adapter may raise for a failed provider call."""

    def __init__(
        self,
        kind: ErrorKind,
        message: str,
        code: str | None = None,
        may_have_cost: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.code = code  # the provider's own error code, if it sent one
        self.may_have_cost = may_have_cost  # the provider may have done the work anyway
        self.retry_after = retry_after  # seconds, if the provider said how long to wait


class ProviderAdapter(Protocol):
    async def chat_completion(self, body: dict[str, Any]) -> dict[str, Any]:
        """Return an OpenAI-shaped chat completion, or raise ProviderError."""
        ...

    def stream_chat_completion(self, body: dict[str, Any]) -> AsyncGenerator[dict[str, Any]]:
        """Yield OpenAI-shaped chunks. Ends normally only if the reply is whole."""
        ...
