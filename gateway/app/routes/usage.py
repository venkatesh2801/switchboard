"""The numbers behind the dashboard. Needs ADMIN_TOKEN."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, BeforeValidator

from app.auth import require_admin
from app.routes.admin import Usd
from app.usage import Period, read_usage

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


class Latency(BaseModel):
    """Half of the replies were faster than p50, and 95 of 100 were faster than p95."""

    p50: int
    p95: int
    p99: int


def named(percentiles: Any) -> Any:
    if isinstance(percentiles, list):
        return dict(zip(["p50", "p95", "p99"], map(round, percentiles), strict=True))
    return percentiles


# Null if no provider finished a reply in that time.
Percentiles = Annotated[Latency | None, BeforeValidator(named)]


class Metrics(BaseModel):
    requests: int
    errors: int
    cache_hits: int
    rescued: int  # a fallback answered after the first choice failed
    input_tokens: int
    output_tokens: int
    cost_usd: Usd
    latency_ms: Percentiles


class Step(Metrics):
    start: datetime  # in the time zone that was asked for


class KeyUsage(Metrics):
    key_id: int | None  # null for requests without a valid key
    name: str | None


class ModelUsage(Metrics):
    model: str | None  # null if the request was refused before its model was read


class ProviderUsage(BaseModel):
    provider: str
    calls: int  # retries count too, so this can be more than the number of requests
    failed_calls: int
    cost_usd: Usd
    latency_ms: Percentiles


class ErrorCount(BaseModel):
    code: str
    requests: int


class Route(BaseModel):
    key_id: int | None
    provider: str | None  # null for a cached reply and for an error
    cache_hit: bool
    failed: bool
    requests: int


class UsageReport(BaseModel):
    since: datetime
    step: str
    totals: Metrics
    over_time: list[Step]
    by_key: list[KeyUsage]
    by_model: list[ModelUsage]
    by_provider: list[ProviderUsage]
    by_error: list[ErrorCount]
    routes: list[Route]


@router.get("/usage")
async def usage(
    request: Request,
    period: Period = Period.WEEK,
    time_zone: Annotated[str, Query(max_length=64, pattern=r"^[A-Za-z0-9_+/-]+$")] = "UTC",
) -> UsageReport:
    report = await read_usage(request.app.state.db, period, time_zone)
    return UsageReport.model_validate(vars(report))
