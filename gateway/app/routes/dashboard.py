"""Serves the dashboard page. The page itself holds no data and asks for ADMIN_TOKEN."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

BUILT_PAGE = Path("dashboard/dist")  # made by npm run build, which the Dockerfile runs

HEADERS = {
    # Only our own files may run, so injected text can't send the admin token anywhere.
    "content-security-policy": (
        "default-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
}


class DashboardFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.update(HEADERS)
        # The names of the assets change with their content. The page keeps its name.
        fixed = path.startswith("assets")
        response.headers["cache-control"] = "max-age=31536000, immutable" if fixed else "no-cache"
        return response


def install(app: FastAPI, folder: Path = BUILT_PAGE) -> None:
    if not folder.is_dir():
        return  # the gateway also works without the page, for example in tests
    app.mount("/dashboard", DashboardFiles(directory=folder, html=True))

    @app.get("/", include_in_schema=False)
    async def home() -> RedirectResponse:
        return RedirectResponse("/dashboard/")
