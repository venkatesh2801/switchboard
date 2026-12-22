"""Gives each request an id, and puts it in the response headers and every log line."""

import logging
import logging.config
import time
import uuid
from contextvars import ContextVar

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Each request runs in its own asyncio task, and each task sees its own value.
current_request_id: ContextVar[str] = ContextVar("request_id", default="-")

logger = logging.getLogger("switchboard")


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = current_request_id.get()
        return True


def configure_logging() -> None:
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "filters": {"request_id": {"()": RequestIdFilter}},
            "formatters": {
                "line": {"format": "%(asctime)s %(levelname)s [%(request_id)s] %(message)s"}
            },
            "handlers": {
                "stderr": {
                    "class": "logging.StreamHandler",
                    "filters": ["request_id"],
                    "formatter": "line",
                }
            },
            "root": {"level": "INFO", "handlers": ["stderr"]},
            "loggers": {
                "uvicorn": {"handlers": [], "propagate": True},
                # Replaced by the line RequestIdMiddleware writes.
                "uvicorn.access": {"handlers": [], "propagate": False},
                "httpx": {"level": "WARNING"},
            },
        }
    )


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid.uuid4())
        current_request_id.set(request_id)
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["response_headers"] = {}  # any step may add to these
        started = time.perf_counter()

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["x-request-id"] = request_id
                headers.update(state["response_headers"])
                elapsed_ms = (time.perf_counter() - started) * 1000
                logger.info(
                    "%s %s %s %.0fms",
                    scope["method"],
                    scope["path"],
                    message["status"],
                    elapsed_ms,
                )
            await send(message)

        await self.app(scope, receive, send_with_headers)
