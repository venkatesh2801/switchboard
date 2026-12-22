"""The public demo page. It needs no key, so it has a limit for all visitors together."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from app.errors import INVALID, GatewayError
from app.keys import ApiKey
from app.rate_limit import enforce_rate_limit
from app.routes.dashboard import BUILT_PAGE, HEADERS
from app.streaming import EventStreamResponse

# Real keys start at 1. Being one key for everybody, it needs no visitor's address, which
# behind a proxy can be made up.
VISITORS = ApiKey(id=0, requests_per_minute=120, budget_usd=None)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=200)
    broken: bool = False  # whether this visitor has broken the main provider
    visitor: str = Field(pattern=r"^[0-9a-f-]{36}$")  # made by the page, new each time it opens


def demo_is_on(request: Request) -> None:
    if not request.app.state.settings.demo_page:
        raise GatewayError(404, "The demo is turned off", INVALID, "demo_off")


def as_visitor(request: Request) -> None:
    request.state.api_key = VISITORS


router = APIRouter(include_in_schema=False)
only_if_on = Depends(demo_is_on)


@router.get("/")
async def home(request: Request) -> RedirectResponse:
    return RedirectResponse("/demo" if request.app.state.settings.demo_page else "/dashboard/")


@router.get("/demo", dependencies=[only_if_on])
async def page() -> Response:
    file = BUILT_PAGE / "demo.html"
    if not file.is_file():
        raise GatewayError(404, "The page has not been built", INVALID, "page_not_built")
    return FileResponse(file, headers=HEADERS | {"cache-control": "no-cache"})


@router.post(
    "/demo/ask", dependencies=[only_if_on, Depends(as_visitor), Depends(enforce_rate_limit)]
)
async def ask(body: Question, request: Request) -> Response:
    state = request.app.state
    return EventStreamResponse(
        state.demo.answer(
            body.question, body.broken, body.visitor, VISITORS, request.state.request_id
        )
    )
