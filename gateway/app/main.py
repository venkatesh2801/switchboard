from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app.breaker import Breaker, SharedState
from app.budget import Budgets
from app.cache import ResponseCache
from app.catalog import ProviderConfig, catalog_for
from app.db import open_database
from app.demo import Demo
from app.errors import install_error_handlers
from app.http_client import AiohttpTransport
from app.keys import KeyStore
from app.metrics import MetricsMiddleware
from app.providers.base import ProviderAdapter
from app.providers.fake import FakeAdapter
from app.providers.groq import GroqAdapter
from app.providers.openrouter import OpenRouterAdapter
from app.rate_limit import RateLimiter
from app.redis_client import open_redis
from app.request_id import RequestIdMiddleware, configure_logging
from app.request_log import RequestLogMiddleware, RequestLogWriter
from app.routes import admin, chat, dashboard, demo, health, metrics, models, usage
from app.settings import Settings


def build_adapter(
    config: ProviderConfig, client: httpx.AsyncClient, settings: Settings
) -> ProviderAdapter:
    if config.kind == "fake":
        return FakeAdapter(client, config.base_url, settings.total_timeout_seconds)

    adapter, secret = {
        "groq": (GroqAdapter, settings.groq_api_key),
        "openrouter": (OpenRouterAdapter, settings.openrouter_api_key),
    }[config.kind]
    api_key = secret.get_secret_value().strip()
    if not api_key:
        raise ValueError(f"PROVIDER_MODE is live, but {config.kind.upper()}_API_KEY is empty")
    return adapter(client, config.base_url, settings.total_timeout_seconds, api_key)


def build_client(settings: Settings) -> httpx.AsyncClient:
    """The one HTTP client for the whole process, so connections are reused."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(
            settings.read_timeout_seconds,  # also used for sending
            connect=settings.connect_timeout_seconds,
            pool=settings.pool_timeout_seconds,
        ),
        transport=AiohttpTransport(settings.max_provider_connections),
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = Settings()
    catalog = catalog_for(settings)
    async with (
        build_client(settings) as client,
        open_database(
            settings.database_url.get_secret_value(),
            settings.db_pool_size,
            settings.db_connect_seconds,
        ) as db,
        open_redis(settings.redis_url.get_secret_value(), settings.redis_connect_seconds) as redis,
    ):
        app.state.settings = settings
        app.state.catalog = catalog
        app.state.adapters = {
            name: build_adapter(config, client, settings)
            for name, config in catalog.providers.items()
        }
        shared = SharedState(redis)
        app.state.breakers = {
            name: Breaker(name, settings.breaker_failures, settings.breaker_pause_seconds, shared)
            for name in catalog.providers
        }
        app.state.db = db
        app.state.keys = KeyStore(db)
        app.state.budgets = Budgets(db)
        app.state.cache = ResponseCache(redis, settings.cache_ttl_seconds)
        app.state.rate_limiter = RateLimiter(redis)
        app.state.request_log = RequestLogWriter(db)
        app.state.demo = Demo(app.state)
        yield
        await app.state.request_log.drain()


configure_logging()
app = FastAPI(title="Switchboard", lifespan=lifespan)
# The last one added runs first, so the request id exists before the log record. The metrics
# see each request last, when its record is complete.
app.add_middleware(RequestLogMiddleware)
app.add_middleware(MetricsMiddleware)
app.add_middleware(RequestIdMiddleware)
install_error_handlers(app)
app.include_router(health.router)
app.include_router(chat.router)
app.include_router(models.router)
app.include_router(admin.router)
app.include_router(usage.router)
app.include_router(metrics.router)
app.include_router(demo.router)
dashboard.install(app)
