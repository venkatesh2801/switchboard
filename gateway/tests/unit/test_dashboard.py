"""The dashboard page is public, holds no data, and may only run its own files."""

import httpx
import pytest
from fastapi import FastAPI

from app.routes import dashboard


@pytest.fixture
async def client(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("the page")
    (tmp_path / "assets" / "index-abc.js").write_text("the code")
    app = FastAPI()
    dashboard.install(app, tmp_path)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
        yield client


async def test_the_page_may_only_run_its_own_files(client):
    page = await client.get("/dashboard/")
    assert page.text == "the page"
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-cache"  # a new version shows at once


async def test_files_with_a_fixed_name_are_kept_by_the_browser(client):
    code = await client.get("/dashboard/assets/index-abc.js")
    assert (code.text, "immutable" in code.headers["cache-control"]) == ("the code", True)


async def test_the_front_door_leads_to_the_dashboard(client):
    assert (await client.get("/")).headers["location"] == "/dashboard/"
    assert (await client.get("/dashboard/nothing-here")).status_code == 404


def test_the_gateway_works_without_the_page(tmp_path):
    app = FastAPI()
    before = len(app.routes)
    dashboard.install(app, tmp_path / "missing")
    assert len(app.routes) == before
