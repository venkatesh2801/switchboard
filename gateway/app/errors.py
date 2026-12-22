"""Every error leaves the gateway in OpenAI's shape, so SDKs can parse it."""

import logging
import math

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.db import DatabaseUnavailable
from app.providers.base import ErrorKind, ProviderError

logger = logging.getLogger("switchboard")

INVALID = "invalid_request_error"
API_ERROR = "api_error"

PROVIDER_ERRORS: dict[ErrorKind, tuple[int, str, str]] = {
    ErrorKind.INVALID_REQUEST: (400, INVALID, "invalid_request"),
    ErrorKind.TOO_LARGE: (413, INVALID, "request_too_large"),
    ErrorKind.AUTH_FAILED: (502, API_ERROR, "provider_auth_failed"),
    ErrorKind.MODEL_MISSING: (502, API_ERROR, "provider_error"),
    ErrorKind.RATE_LIMITED: (429, "rate_limit_error", "provider_rate_limited"),
    ErrorKind.TIMEOUT: (504, API_ERROR, "provider_timeout"),
    ErrorKind.UNREACHABLE: (502, API_ERROR, "provider_unreachable"),
    ErrorKind.OVERLOADED: (503, API_ERROR, "gateway_overloaded"),
    ErrorKind.PAUSED: (503, API_ERROR, "provider_paused"),
    ErrorKind.FAILED: (502, API_ERROR, "provider_error"),
}


class GatewayError(Exception):
    """A request the gateway itself refuses."""

    def __init__(
        self,
        status: int,
        message: str,
        type_: str,
        code: str | None = None,
        param: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.body = {"message": message, "type": type_, "param": param, "code": code}


def _respond(
    request: Request, error: GatewayError, headers: dict[str, str] | None = None
) -> JSONResponse:
    request.state.record.error_code = error.body["code"]
    return JSONResponse({"error": error.body}, status_code=error.status, headers=headers)


async def on_gateway_error(request: Request, exc: GatewayError) -> JSONResponse:
    # OpenAI SDKs retry a 429 by themselves. An empty budget won't refill in a few seconds.
    no_retry = exc.body["code"] == "budget_exceeded"
    return _respond(request, exc, {"x-should-retry": "false"} if no_retry else None)


def describe(exc: ProviderError) -> GatewayError:
    """What the client is told about a provider's failure."""
    status, type_, code = PROVIDER_ERRORS[exc.kind]
    if exc.kind is ErrorKind.AUTH_FAILED:
        # The provider's message may quote part of our key.
        return GatewayError(status, "The provider rejected the gateway", type_, code)
    if exc.kind is ErrorKind.INVALID_REQUEST:
        code = exc.code or code
    return GatewayError(status, exc.message, type_, code)


async def on_provider_error(request: Request, exc: ProviderError) -> JSONResponse:
    headers = {}
    if exc.kind in (ErrorKind.RATE_LIMITED, ErrorKind.PAUSED):  # here waiting does help
        if exc.retry_after is not None:
            headers["retry-after"] = str(math.ceil(exc.retry_after))
    elif exc.kind is not ErrorKind.OVERLOADED:
        # The gateway has already tried again. If the SDK did too, three calls would become nine.
        headers["x-should-retry"] = "false"
    return _respond(request, describe(exc), headers)


async def on_database_error(request: Request, exc: DatabaseUnavailable) -> JSONResponse:
    logger.error("Database unavailable: %s", exc)
    message = "The gateway can't reach its database"
    return _respond(request, GatewayError(503, message, API_ERROR, "database_unavailable"))


async def on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0]
    param = None
    message = first["msg"]
    if first["type"] == "json_invalid":
        message = "Request body is not valid JSON"
    else:
        param = ".".join(str(part) for part in first["loc"] if part != "body") or None
        if param:
            message = f"{param}: {message}"
    return _respond(request, GatewayError(400, message, INVALID, "invalid_request", param))


async def on_http_error(request: Request, exc: HTTPException) -> JSONResponse:
    return _respond(request, GatewayError(exc.status_code, str(exc.detail), INVALID))


async def on_unexpected_error(request: Request, _: Exception) -> JSONResponse:
    # The traceback goes to the server log. The client gets only the request id.
    # This runs outside RequestIdMiddleware, so it adds the header itself.
    error = GatewayError(500, "Internal gateway error", API_ERROR, "internal_error")
    return _respond(request, error, {"x-request-id": request.state.request_id})


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(GatewayError, on_gateway_error)
    app.add_exception_handler(ProviderError, on_provider_error)
    app.add_exception_handler(DatabaseUnavailable, on_database_error)
    app.add_exception_handler(RequestValidationError, on_validation_error)
    app.add_exception_handler(HTTPException, on_http_error)
    app.add_exception_handler(Exception, on_unexpected_error)
