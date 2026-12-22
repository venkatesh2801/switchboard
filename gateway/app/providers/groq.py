from typing import Any, ClassVar

from app.providers.base import ErrorKind
from app.providers.openai_http import OpenAIHttpAdapter


class GroqAdapter(OpenAIHttpAdapter):
    """Groq speaks OpenAI's format, with a few status codes of its own.

    https://console.groq.com/docs/errors
    """

    kind_by_status: ClassVar[dict[int, ErrorKind]] = OpenAIHttpAdapter.kind_by_status | {
        413: ErrorKind.INVALID_REQUEST,  # the request is too large
        498: ErrorKind.RATE_LIMITED,  # Groq's "flex tier" has no capacity left
    }

    def _error_of(self, reply: dict[str, Any]) -> Any:
        """Groq may also say in its own field why it stopped a stream early."""
        return super()._error_of(reply) or (reply.get("x_groq") or {}).get("error")
