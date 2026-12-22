from typing import Any, ClassVar

from app.providers.base import ErrorKind
from app.providers.openai_http import OpenAIHttpAdapter


class OpenRouterAdapter(OpenAIHttpAdapter):
    """OpenRouter passes requests on to many hosts, and answers in OpenAI's format.

    https://openrouter.ai/docs/api_reference/errors-and-debugging
    """

    kind_by_status: ClassVar[dict[int, ErrorKind]] = OpenAIHttpAdapter.kind_by_status | {
        402: ErrorKind.AUTH_FAILED,  # no credits left: like a wrong key, only the owner can fix it
        408: ErrorKind.TIMEOUT,
    }

    def _error_of(self, reply: dict[str, Any]) -> Any:
        """OpenRouter may also put the error next to the part of the reply that was written."""
        if error := super()._error_of(reply):
            return error
        for choice in reply.get("choices") or []:
            if choice.get("error") or choice.get("finish_reason") == "error":
                return choice.get("error") or "The provider failed during the reply"
        return None
