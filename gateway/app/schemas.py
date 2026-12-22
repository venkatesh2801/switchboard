from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ChatCompletionRequest(BaseModel):
    """Only the fields the gateway needs. Everything else passes through."""

    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    messages: list[dict[str, Any]] = Field(min_length=1)
    stream: bool | None = None

    def to_provider_body(self, provider_model: str) -> dict[str, Any]:
        """The JSON the client sent, with the alias swapped for the provider's model name."""
        return self.model_dump(exclude_unset=True) | {"model": provider_model}
