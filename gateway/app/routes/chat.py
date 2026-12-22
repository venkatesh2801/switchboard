from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.attempts import ask_providers
from app.auth import require_api_key
from app.cache import cache_key
from app.errors import INVALID, GatewayError
from app.rate_limit import enforce_rate_limit
from app.schemas import ChatCompletionRequest

router = APIRouter(dependencies=[Depends(require_api_key)])


@router.post("/v1/chat/completions", dependencies=[Depends(enforce_rate_limit)])
async def chat_completions(body: ChatCompletionRequest, request: Request) -> JSONResponse:
    record = request.state.record  # becomes the request_logs row
    record.set_requested_model(body.model)

    if body.stream:
        raise GatewayError(
            400, "Streaming is not supported yet", INVALID, "streaming_not_supported", "stream"
        )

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
    key = cache_key(api_key.id, first, body.to_provider_body(first.provider_model))
    # The standard header: no-cache asks for a new reply, no-store also keeps it out of the cache.
    wishes = request.headers.get("cache-control", "").lower()
    may_store = state.cache.enabled and "no-store" not in wishes
    may_read = may_store and "no-cache" not in wishes

    if may_read and (saved := await state.cache.get(key)):
        headers["x-switchboard-cache"] = "hit"
        record.cache_hit = True
        record.set_usage(saved)
        return JSONResponse(saved)

    headers["x-switchboard-cache"] = "miss" if may_read else "bypass"
    try:
        completion = await ask_providers(state, api_key, targets, body, record)
    finally:
        headers["x-switchboard-provider"] = record.provider  # the last one asked
    # A reply from a fallback is not saved: the first choice should answer once it is back.
    if may_store and not record.fell_back:
        await state.cache.put(key, completion)
    return JSONResponse(completion)
