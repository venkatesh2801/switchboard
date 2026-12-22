from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from app.attempts import ask_providers, complete
from app.auth import require_api_key
from app.body import JsonBody
from app.cache import cache_key
from app.errors import INVALID, GatewayError
from app.private_data import PrivateData
from app.rate_limit import enforce_rate_limit
from app.schemas import ChatCompletionRequest
from app.streaming import (
    ChatStreamResponse,
    EventStreamResponse,
    replay,
    start_stream,
    stream_options,
)

# Enough for pictures inside a prompt.
Body = Annotated[ChatCompletionRequest, Depends(JsonBody(ChatCompletionRequest, 5_000_000))]

router = APIRouter(dependencies=[Depends(require_api_key)])


@router.post("/v1/chat/completions", dependencies=[Depends(enforce_rate_limit)])
async def chat_completions(body: Body, request: Request) -> Response:
    record = request.state.record  # becomes the request_logs row
    record.set_requested_model(body.model)

    state = request.app.state
    targets = state.catalog.targets(body.model)
    if not targets:
        raise GatewayError(
            404, f"Unknown model {body.model!r}", INVALID, "model_not_found", "model"
        )
    first = targets[0]
    record.provider = first.provider
    record.provider_model = first.provider_model

    headers = request.state.response_headers
    headers["x-switchboard-provider"] = first.provider
    api_key = request.state.api_key

    private = PrivateData()
    if state.settings.hide_private_data:
        # First of all, so neither a provider nor the cache gets to see the real values.
        body = private.hide(body)
        headers["x-switchboard-hidden"] = str(len(private.values))

    key = cache_key(api_key.id, first, body.to_provider_body(first.provider_model))
    # The standard header: no-cache asks for a new reply, no-store also keeps it out of the cache.
    wishes = request.headers.get("cache-control", "").lower()
    may_store = state.cache.enabled and "no-store" not in wishes
    may_read = may_store and "no-cache" not in wishes

    if may_read and (saved := await state.cache.get(key)):
        headers["x-switchboard-cache"] = "hit"
        record.cache_hit = True
        record.set_usage(saved)
        saved = private.restore(saved)
        if body.stream:
            wants_usage = bool(stream_options(body).get("include_usage"))
            return EventStreamResponse(replay(saved, wants_usage))
        return JSONResponse(saved)

    headers["x-switchboard-cache"] = "miss" if may_read else "bypass"
    try:
        ask_once = start_stream if body.stream else complete
        reply = await ask_providers(ask_once, state, api_key, targets, body, record)
    finally:
        headers["x-switchboard-provider"] = record.provider  # the last one asked
    # A reply from a fallback is not saved: the first choice should answer once it is back.
    may_store = may_store and not record.fell_back
    if body.stream:
        if may_store:
            reply.save_with(partial(state.cache.put, key))
        reply.restore_with(private)
        return ChatStreamResponse(reply)
    if may_store:
        await state.cache.put(key, reply)
    return JSONResponse(private.restore(reply))
