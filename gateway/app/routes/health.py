from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/health")
async def health(request: Request) -> dict[str, str]:
    """Says the process is up. It doesn't check Postgres, so an outage there can't restart it."""
    return {"status": "ok", "provider_mode": request.app.state.settings.provider_mode}
