from typing import Any

from fastapi import APIRouter, Depends, Request

from app.auth import require_api_key

router = APIRouter(dependencies=[Depends(require_api_key)])


@router.get("/v1/models")
async def list_models(request: Request) -> dict[str, Any]:
    """The names clients may ask for, in OpenAI's shape."""
    return {
        "object": "list",
        "data": [
            {"id": name, "object": "model", "created": 0, "owned_by": alias.provider}
            for name, alias in request.app.state.catalog.models.items()
        ],
    }
