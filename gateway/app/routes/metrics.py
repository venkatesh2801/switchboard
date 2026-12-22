from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.auth import require_admin
from app.metrics import note_pauses

router = APIRouter()


@router.get("/metrics", dependencies=[Depends(require_admin)])
async def metrics(request: Request) -> Response:
    """For Prometheus, which asks every few seconds. It works without Postgres and Redis."""
    await note_pauses(request.app.state.breakers)
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
