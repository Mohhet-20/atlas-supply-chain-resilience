"""Anomaly API: unusual lead times and demand periods, scored against each series' own earlier values."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.anomaly import service
from app.anomaly.detect import Params
from app.api.v1.deps import DbSession
from app.core.auth import Actor, Role, require
from app.core.errors import DomainValidationError
from app.leadtime.runs import limits_from
from app.schemas.common import ErrorResponse

router = APIRouter(prefix="/anomalies", tags=["anomalies"])
ERR = {k: {"model": ErrorResponse} for k in (401, 403, 422)}
Viewer = Annotated[Actor, Depends(require(Role.VIEWER))]
Ident = Annotated[int | None, Query(ge=1, le=2**31 - 1)]
Window = Annotated[int, Query(ge=3, le=365, description="Earlier values each value is compared with.")]
MinHistory = Annotated[int, Query(ge=3, le=365, description="Fewer earlier values than this: not scored.")]
Threshold = Annotated[float, Query(ge=1, le=20, description="Flag when |modified z| is at least this.")]
Limit = Annotated[int, Query(ge=1, le=500)]
MAX_DEMAND_ROWS = 50_000


def _params(window: int, min_history: int, threshold: float) -> Params:
    try:
        return Params(window, min_history, threshold)
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc


@router.get("/lead-time", responses=ERR, summary="Completed deliveries with an unusual lead time for their supplier")
def lead_time(
    request: Request,
    db: DbSession,
    _a: Viewer,
    group_by: Literal["supplier", "lane"] = "supplier",
    supplier_id: Ident = None,
    product_id: Ident = None,
    window: Window = 30,
    min_history: MinHistory = 8,
    threshold: Threshold = 3.5,
    limit: Limit = 100,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    params = _params(window, min_history, threshold)
    at = as_of or datetime.now(timezone.utc)
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    max_records = limits_from(request.app.state.settings).max_records
    with db.begin():
        return service.lead_time_anomalies(
            db, as_of=at, params=params, group_by=group_by, supplier_id=supplier_id, product_id=product_id,
            max_records=max_records, limit=limit,
        )  # fmt: skip


@router.get("/demand", responses=ERR, summary="Demand periods with an unusual quantity for their product and facility")
def demand(
    db: DbSession,
    _a: Viewer,
    product_id: Ident = None,
    facility_id: Ident = None,
    window: Window = 30,
    min_history: MinHistory = 8,
    threshold: Threshold = 3.5,
    limit: Limit = 100,
) -> dict[str, Any]:
    params = _params(window, min_history, threshold)
    with db.begin():
        return service.demand_anomalies(
            db, params=params, product_id=product_id, facility_id=facility_id, max_records=MAX_DEMAND_ROWS, limit=limit
        )
