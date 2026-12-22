"""Reads a JSON body only after the caller has been checked, and only up to a limit.

FastAPI's own way reads the whole body before it runs any dependency. Then a stranger without
a key could fill the memory of a small server with large requests.
"""

from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError
from starlette.requests import ClientDisconnect

from app.errors import INVALID, GatewayError


class JsonBody:
    """A dependency. It runs after the route's own dependencies, which check the caller."""

    def __init__(self, model: type[BaseModel], most_bytes: int) -> None:
        self._model = model
        self._most_bytes = most_bytes

    async def __call__(self, request: Request) -> Any:
        body = bytearray()
        try:
            async for piece in request.stream():
                body += piece
                if len(body) > self._most_bytes:
                    raise GatewayError(
                        413,
                        f"The request body is larger than {self._most_bytes:,} bytes",
                        INVALID,
                        "request_too_large",
                    )
        except ClientDisconnect as exc:
            raise GatewayError(400, "The request body stopped halfway", INVALID) from exc

        try:
            return self._model.model_validate_json(body)
        except ValidationError as exc:
            raise RequestValidationError(exc.errors()) from exc
