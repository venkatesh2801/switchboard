"""The public demo page. It needs no key, so it has a limit for all visitors together."""

import math
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from app.body import JsonBody
from app.errors import INVALID, GatewayError
from app.routes.dashboard import BUILT_PAGE, HEADERS
from app.streaming import EventStreamResponse


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=200)
    broken: bool = False  # whether this visitor has broken the main provider
    visitor: str = Field(pattern=r"^[0-9a-f-]{36}$")  # made by the page, new each time it opens


def demo_is_on(request: Request) -> None:
    if not request.app.state.settings.demo_page:
        raise GatewayError(404, "The demo is turned off", INVALID, "demo_off")


def wait_for_a_turn(request: Request) -> None:
    seconds = math.ceil(request.app.state.demo.seconds_until_a_turn())
    if seconds:
        request.state.response_headers["retry-after"] = str(seconds)
        raise GatewayError(
            429,
            f"Too many questions from all visitors together. Try again in {seconds} s",
            "rate_limit_error",
            "rate_limit_exceeded",
        )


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


@router.post("/demo/ask", dependencies=[only_if_on, Depends(wait_for_a_turn)])
async def ask(
    body: Annotated[Question, Depends(JsonBody(Question, 10_000))], request: Request
) -> Response:
    return EventStreamResponse(
        request.app.state.demo.answer(
            body.question, body.broken, body.visitor, request.state.request_id
        )
    )
