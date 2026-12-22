from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.auth import require_api_key
from app.cache import cache_key
from app.catalog import ModelAlias
from app.errors import INVALID, GatewayError
from app.providers.base import ProviderError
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

    alias = request.app.state.catalog.models.get(body.model)
    if alias is None:
        raise GatewayError(
            404, f"Unknown model {body.model!r}", INVALID, "model_not_found", "model"
        )

    headers = request.state.response_headers
    headers["x-switchboard-provider"] = alias.provider
    record.provider = alias.provider
    record.provider_model = alias.provider_model

    provider_body = body.to_provider_body(alias.provider_model)
    cache = request.app.state.cache
    key = cache_key(request.state.api_key.id, alias, provider_body)
    # The standard header: no-cache asks for a new reply, no-store also keeps it out of the cache.
    wishes = request.headers.get("cache-control", "").lower()
    may_store = cache.enabled and "no-store" not in wishes
    may_read = may_store and "no-cache" not in wishes

    if may_read and (saved := await cache.get(key)):
        headers["x-switchboard-cache"] = "hit"
        record.cache_hit = True
        record.set_usage(saved)
        return JSONResponse(saved)

    headers["x-switchboard-cache"] = "miss" if may_read else "bypass"
    completion = await ask_provider(request, alias, provider_body)
    if may_store:
        await cache.put(key, completion)
    return JSONResponse(completion)


async def ask_provider(
    request: Request, alias: ModelAlias, provider_body: dict[str, Any]
) -> dict[str, Any]:
    """Call the provider inside the key's budget."""
    record = request.state.record
    adapter = request.app.state.adapters[alias.provider]
    budgets = request.app.state.budgets

    hold = await budgets.hold(request.state.api_key, alias, provider_body)
    try:
        completion = await adapter.chat_completion(provider_body)
    except ProviderError as exc:
        tokens = None if exc.may_have_cost else 0
        await budgets.settle(hold, tokens, tokens)
        raise
    record.set_usage(completion)
    await budgets.settle(hold, record.prompt_tokens, record.completion_tokens)
    return completion
