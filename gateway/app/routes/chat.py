from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.errors import INVALID, GatewayError
from app.schemas import ChatCompletionRequest

router = APIRouter()


@router.post("/v1/chat/completions")
async def chat_completions(body: ChatCompletionRequest, request: Request) -> JSONResponse:
    if body.stream:
        raise GatewayError(
            400, "Streaming is not supported yet", INVALID, "streaming_not_supported", "stream"
        )

    alias = request.app.state.catalog.models.get(body.model)
    if alias is None:
        raise GatewayError(
            404, f"Unknown model {body.model!r}", INVALID, "model_not_found", "model"
        )

    request.state.provider = alias.provider  # becomes the x-switchboard-provider header
    adapter = request.app.state.adapters[alias.provider]
    return JSONResponse(await adapter.chat_completion(body.to_provider_body(alias.provider_model)))
