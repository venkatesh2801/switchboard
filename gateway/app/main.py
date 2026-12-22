from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app.catalog import load_catalog
from app.errors import install_error_handlers
from app.providers.fake import FakeAdapter
from app.request_id import RequestIdMiddleware, configure_logging
from app.routes import chat, health
from app.settings import Settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    catalog = load_catalog(Settings().models_file)
    # One client for the whole process, so connections are reused.
    # It keeps httpx's default 5s timeouts until layer 2 sets them deliberately.
    async with httpx.AsyncClient() as client:
        app.state.catalog = catalog
        app.state.adapters = {
            name: FakeAdapter(client, provider.base_url)
            for name, provider in catalog.providers.items()
        }
        yield


configure_logging()
app = FastAPI(title="Switchboard", lifespan=lifespan)
app.add_middleware(RequestIdMiddleware)
install_error_handlers(app)
app.include_router(health.router)
app.include_router(chat.router)
