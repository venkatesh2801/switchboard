"""Fake LLM provider: looks like OpenAI's chat completions API, fails on command.

The model name in the request picks the behaviour. See scenarios.py.
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.replies import ChatRequest, error
from app.scenarios import SCENARIOS

app = FastAPI(title="Fake provider")


@app.exception_handler(RequestValidationError)
async def bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default is a 422 with its own body shape. OpenAI sends a 400.
    first = exc.errors()[0]
    param = ".".join(str(part) for part in first["loc"][1:]) or None
    return error(400, first["msg"], "invalid_request_error", "invalid_request", param=param)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/chat/completions")
async def chat_completions(req: ChatRequest):
    scenario = SCENARIOS.get(req.model)
    if scenario is None:
        return error(404, f"The model '{req.model}' does not exist. Try: {', '.join(SCENARIOS)}",
                     "invalid_request_error", "model_not_found", param="model")
    return await scenario(req)
