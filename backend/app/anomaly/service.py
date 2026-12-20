"""Anomalies in recorded delivery lead times and demand, computed at request time from stored observations (read-only)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.anomaly.detect import METHOD_VERSION, Params, score_series
from app.core.errors import DomainValidationError
from app.leadtime.analytics import partition
from app.leadtime.config import LeadTimeConfig
from app.leadtime.resolve import load_deliveries
from app.models.facility import Facility
from app.models.inventory import DemandKind, DemandObservation
from app.models.product import Product
from app.models.supplier import Supplier

LIMITATIONS = [
    "An anomaly is a value that is unusual against the same series' own earlier values. It is not a disruption, a data "
    "error or a cause; it is a prompt to look.",
    "Each value is compared only with values before it, so the first values of every series cannot be scored "
    "(INSUFFICIENT_HISTORY).",
    "The detector assumes the recent past is a fair baseline. After a lasting shift (a new lane, a new contract) it "
    "flags the first values after the shift and then adapts as the window fills with the new level.",
    "No seasonality adjustment: a regular seasonal peak can be flagged if the window does not contain the last one.",
]


def _names(session: Session, model: type, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    return {i: n for i, n in session.execute(select(model.id, model.name).where(model.id.in_(sorted(ids))))}


def _summary(series: list[dict[str, Any]], anomalies: list[dict[str, Any]], scored: int) -> dict[str, Any]:
    return {
        "series": len(series),
        "values_scored": scored,
        "anomalies": len(anomalies),
        "high": sum(1 for a in anomalies if a["direction"] == "HIGH"),
        "low": sum(1 for a in anomalies if a["direction"] == "LOW"),
    }


def lead_time_anomalies(
    session: Session, *, as_of: datetime, params: Params, group_by: str, supplier_id: int | None,
    product_id: int | None, max_records: int, limit: int,
) -> dict[str, Any]:  # fmt: skip
    """Completed deliveries whose order-to-receipt lead time (calendar days) is unusual for their supplier or lane."""
    ds = load_deliveries(session, as_of=as_of, supplier_id=supplier_id, product_id=product_id, limit=max_records + 1)
    if len(ds) > max_records:
        raise DomainValidationError(
            f"The scope holds more than {max_records} order lines; narrow it by supplier or product."
        )
    cfg = LeadTimeConfig()
    parts = partition(ds, cfg, as_of)
    groups: dict[tuple[int | None, int | None], list] = defaultdict(list)
    for o in parts["with_value"]:
        key = (o.d.supplier_id, o.d.destination_id if group_by == "lane" else None)
        groups[key].append(o)
    sup_names = _names(session, Supplier, {k[0] for k in groups if k[0]})
    fac_names = _names(session, Facility, {k[1] for k in groups if k[1]})
    series, anomalies, scored = [], [], 0
    for key in sorted(groups, key=lambda k: (k[0] or 0, k[1] or 0)):
        obs = sorted(groups[key], key=lambda o: (o.ref_at, o.d.key))
        scores = score_series([float(o.value) for o in obs], params)
        n_scored = sum(1 for s in scores if s.status == "SCORED")
        flagged = [s for s in scores if s.anomalous]
        scored += n_scored
        series.append({"supplier_id": key[0], "supplier_name": sup_names.get(key[0]) if key[0] else None,
                       "destination_facility_id": key[1], "destination_name": fac_names.get(key[1]) if key[1] else None,
                       "observations": len(obs), "scored": n_scored, "anomalies": len(flagged)})  # fmt: skip
        for s in flagged:
            o = obs[s.index]
            anomalies.append(s.as_dict() | {
                "delivery_ref": o.d.ref, "product_id": o.d.product_id, "supplier_id": o.d.supplier_id,
                "supplier_name": sup_names.get(o.d.supplier_id) if o.d.supplier_id else None,
                "destination_facility_id": o.d.destination_id, "completed_at": o.ref_at.isoformat() if o.ref_at else None,
            })  # fmt: skip
    anomalies.sort(key=lambda a: (-(abs(a["z"]) if a["z"] is not None else float("inf")), a["delivery_ref"]))
    return {
        "method_version": METHOD_VERSION, "as_of": as_of.isoformat(), "params": params.__dict__, "group_by": group_by,
        "measure": {"definition": cfg.definition, "unit": cfg.unit,
                    "excluded": parts["excluded"], "missing_timestamps": parts["missing_timestamps"]},
        "summary": _summary(series, anomalies, scored), "series": series[:limit], "anomalies": anomalies[:limit],
        "limitations": LIMITATIONS,
    }  # fmt: skip


def demand_anomalies(
    session: Session, *, params: Params, product_id: int | None, facility_id: int | None, max_records: int, limit: int
) -> dict[str, Any]:
    """Demand periods whose quantity is unusual for their product, facility and demand kind. Adjustments are excluded."""
    D = DemandObservation
    # Column rows, not ORM objects: building ~50,000 mapped instances took over half the request (see report_benchmark).
    q = select(D.product_id, D.facility_id, D.kind, D.period_start, D.period_end, D.quantity, D.unit)
    q = q.where(D.kind != DemandKind.ADJUSTMENT)
    if product_id:
        q = q.where(DemandObservation.product_id == product_id)
    if facility_id:
        q = q.where(DemandObservation.facility_id == facility_id)
    rows = list(session.execute(q.order_by(D.period_start, D.id).limit(max_records + 1)))
    if len(rows) > max_records:
        raise DomainValidationError(
            f"The scope holds more than {max_records} demand periods; narrow it by product or facility."
        )
    groups: dict[tuple[int, int, str], list[Any]] = defaultdict(list)
    for r in rows:
        groups[(r.product_id, r.facility_id, r.kind.value)].append(r)
    prod_names = _names(session, Product, {k[0] for k in groups})
    fac_names = _names(session, Facility, {k[1] for k in groups})
    series, anomalies, scored = [], [], 0
    for key in sorted(groups):
        obs = groups[key]
        scores = score_series([float(o.quantity) for o in obs], params)
        flagged = [s for s in scores if s.anomalous]
        n_scored = sum(1 for s in scores if s.status == "SCORED")
        scored += n_scored
        series.append({"product_id": key[0], "product_name": prod_names.get(key[0]), "facility_id": key[1],
                       "facility_name": fac_names.get(key[1]), "kind": key[2], "periods": len(obs), "scored": n_scored,
                       "anomalies": len(flagged), "intermittent": bool(scores and scores[-1].intermittent)})  # fmt: skip
        for s in flagged:
            o = obs[s.index]
            anomalies.append(s.as_dict() | {
                "product_id": o.product_id, "product_name": prod_names.get(o.product_id), "facility_id": o.facility_id,
                "facility_name": fac_names.get(o.facility_id), "kind": o.kind.value, "unit": o.unit,
                "period_start": o.period_start.isoformat(), "period_end": o.period_end.isoformat(),
            })  # fmt: skip
    anomalies.sort(key=lambda a: (-(abs(a["z"]) if a["z"] is not None else float("inf")), a["period_start"]))
    return {
        "method_version": METHOD_VERSION, "params": params.__dict__,
        "summary": _summary(series, anomalies, scored), "series": series[:limit], "anomalies": anomalies[:limit],
        "limitations": LIMITATIONS,
    }  # fmt: skip
