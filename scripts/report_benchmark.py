"""Benchmark of the request-time analytical reports on SYNTHETIC data (measures the software on this machine only).

Times ``GET /graph/vulnerability``, ``GET /anomalies/demand`` and ``GET /anomalies/lead-time`` end to end through the
API (in-process TestClient, throw-away SQLite database), at several sizes. For each it records the first ("cold")
request, the median and maximum of the following ("warm") requests, SQL statements per request and peak Python memory.
Deliveries go through the real import path; network and demand rows are inserted through the ORM.

Usage (from backend/): python ../scripts/report_benchmark.py [--reps 7] [--out FILE]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import platform
import random
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from alembic import command  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.db.migrations_check import alembic_config  # noqa: E402
from app.leadtime import ingest as dingest  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.delivery import DeliveryImportKind, DeliverySnapshot  # noqa: E402
from app.models.enums import EdgeStatus, EntityStatus, FacilityType, Provenance, RelationshipType  # noqa: E402
from app.models.facility import Facility  # noqa: E402
from app.models.inventory import DemandKind, DemandObservation, ImportKind, ImportStatus, InventoryImportBatch  # noqa: E402
from app.models.product import Product, ProductLink, ProductLinkType  # noqa: E402
from app.models.relationship import SupplyRelationship  # noqa: E402
from app.models.supplier import Supplier  # noqa: E402
from tests.quality_helpers import TABLE, h  # noqa: E402

API = "/api/v1"
NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
SIZES = {
    # suppliers, facilities, products, demand series x weekly periods, delivered order lines
    "small": dict(sup=100, fac=200, prod=200, series=50, periods=52, deliveries=2_000),
    "medium": dict(sup=400, fac=800, prod=800, series=200, periods=104, deliveries=8_000),
    "large": dict(sup=1_000, fac=2_000, prod=2_000, series=480, periods=104, deliveries=19_000),
}


def seed(eng, n: dict, r: random.Random) -> None:
    with Session(eng) as s:
        s.add_all(
            Supplier(
                supplier_code=f"BS{i}",
                name=f"Synthetic Supplier {i}",
                name_normalized=f"synthetic supplier {i}",
                country_or_region=f"Region {i % 30}",
                category="Parts",
                status=EntityStatus.ACTIVE,
                provenance=Provenance.SYNTHETIC_DEMO,
            )
            for i in range(n["sup"])
        )
        s.add_all(
            Facility(
                facility_code=f"BF{i}",
                name=f"Synthetic Plant {i}",
                name_normalized=f"synthetic plant {i}",
                facility_type=FacilityType.MANUFACTURING,
                country_or_region=f"Region {i % 30}",
                status=EntityStatus.ACTIVE,
                provenance=Provenance.SYNTHETIC_DEMO,
            )
            for i in range(n["fac"])
        )
        s.add_all(
            Product(
                product_code=f"BP{i}",
                name=f"Synthetic Product {i}",
                name_normalized=f"synthetic product {i}",
                unit_of_measure="EA",
                status=EntityStatus.ACTIVE,
                provenance=Provenance.SYNTHETIC_DEMO,
            )
            for i in range(n["prod"])
        )
        s.flush()
        rels, links, k = [], [], 0
        for f in range(1, n["fac"] + 1):
            for sup in r.sample(range(1, n["sup"] + 1), k=r.randint(1, 3)):
                k += 1
                rels.append(
                    SupplyRelationship(
                        relationship_code=f"BR{k}",
                        relationship_type=RelationshipType.SUPPLIES,
                        supplier_id=sup,
                        target_facility_id=f,
                        provenance=Provenance.SYNTHETIC_DEMO,
                        status=EdgeStatus.CONFIRMED,
                    )
                )
            if f > 1 and r.random() < 0.5:
                k += 1
                rels.append(
                    SupplyRelationship(
                        relationship_code=f"BR{k}",
                        relationship_type=RelationshipType.TRANSFERS_TO,
                        source_facility_id=r.randint(1, f - 1),
                        target_facility_id=f,
                        provenance=Provenance.SYNTHETIC_DEMO,
                        status=EdgeStatus.CONFIRMED,
                    )
                )
        for p in range(1, n["prod"] + 1):
            for f in r.sample(range(1, n["fac"] + 1), k=r.randint(1, 2)):
                k += 1
                links.append(
                    ProductLink(
                        link_code=f"BL{k}",
                        link_type=ProductLinkType.PRODUCES,
                        product_id=p,
                        facility_id=f,
                        provenance=Provenance.SYNTHETIC_DEMO,
                        status=EdgeStatus.CONFIRMED,
                    )
                )
        s.add_all(rels + links)
        batch = InventoryImportBatch(
            batch_uid="BENCH-DEMAND",
            kind=ImportKind.DEMAND,
            fingerprint="bench" * 8,
            status=ImportStatus.COMPLETED,
            source_label="synthetic",
            provenance=Provenance.SYNTHETIC_DEMO,
            file_format="CSV",
            requested_by="bench",
        )
        s.add(batch)
        s.flush()
        start = date(2024, 6, 3)
        obs = []
        for i in range(n["series"]):
            pid, fid = i % n["prod"] + 1, i // n["prod"] + 1
            for w in range(n["periods"]):
                q = max(0.0, r.gauss(100, 15)) * (4 if r.random() < 0.01 else 1)
                ps = start + timedelta(weeks=w)
                obs.append(
                    DemandObservation(
                        product_id=pid,
                        facility_id=fid,
                        batch_id=batch.id,
                        kind=DemandKind.CONSUMPTION,
                        period_start=ps,
                        period_end=ps + timedelta(weeks=1),
                        quantity=round(q, 1),
                        unit="EA",
                        row_hash=f"{i}-{w}",
                        provenance=Provenance.SYNTHETIC_DEMO,
                        source_label="synthetic",
                    )
                )
        s.add_all(obs)
        s.commit()


def delivery_csv(n: dict, r: random.Random, lo: int, hi: int) -> bytes:
    buf = io.StringIO()
    cols = [
        "delivery_ref",
        "product_code",
        "destination_facility_code",
        "supplier_code",
        "quantity",
        "unit",
        "order_at",
        "arrived_at",
        "received_at",
        "status",
        "observed_at",
    ]
    wr = csv.DictWriter(buf, fieldnames=cols)
    wr.writeheader()
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    for i in range(lo, hi):
        sup = i % min(n["sup"], 200)
        order = NOW - timedelta(days=30 + 700 * (1 - i / n["deliveries"]))
        arrive = order + timedelta(days=max(2.0, r.gauss(14 + sup % 10, 3)))
        wr.writerow(
            {
                "delivery_ref": f"PO-{i:06d}",
                "product_code": f"BP{i % n['prod']}",
                "destination_facility_code": f"BF{i % n['fac']}",
                "supplier_code": f"BS{sup}",
                "quantity": 100,
                "unit": "EA",
                "order_at": iso(order),
                "arrived_at": iso(arrive),
                "received_at": iso(arrive + timedelta(hours=4)),
                "status": "DELIVERED",
                "observed_at": iso(arrive + timedelta(hours=5)),
            }
        )
    return buf.getvalue().encode()


def import_deliveries(app, n: dict, r: random.Random) -> int:
    for lo in range(0, n["deliveries"], 5_000):
        data = delivery_csv(n, r, lo, min(lo + 5_000, n["deliveries"]))
        with app.state.session_factory() as s, s.begin():
            dingest.commit(
                s,
                DeliveryImportKind.DELIVERIES,
                data,
                source_label="synthetic",
                provenance=Provenance.SYNTHETIC_DEMO,
                requested_by="bench",
                file_name="bench.csv",
                atomic=False,
                fmt="CSV",
                encoding=None,
                delimiter=",",
                mapping=None,
                time_zone="UTC",
                date_format="%Y-%m-%d",
                max_rows=20_000,
                chronology_tolerance_hours=0.0,
            )
    with app.state.session_factory() as s:
        return s.scalar(select(func.count()).select_from(DeliverySnapshot)) or 0


def measure(c: TestClient, counter: dict, path: str, reps: int) -> dict:
    """First request = cold; then ``reps`` timed warm requests; then one more under tracemalloc for peak memory only."""
    out: dict = {}
    times, stmts = [], []
    for i in range(reps + 1):
        counter["n"] = 0
        t = time.perf_counter()
        res = c.get(API + path, headers=h("viewer"))
        dt = (time.perf_counter() - t) * 1000
        if res.status_code != 200:
            raise SystemExit(f"{path}: HTTP {res.status_code} {res.text[:300]}")
        if i == 0:
            out["cold_ms"] = round(dt, 1)
            out["body"] = res.json()
        else:
            times.append(dt)
        stmts.append(counter["n"])
    tracemalloc.start()
    c.get(API + path, headers=h("viewer"))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    out |= {
        "warm_median_ms": round(statistics.median(times), 1),
        "warm_max_ms": round(max(times), 1),
        "warm_n": len(times),
        "sql_statements": sorted(set(stmts)),
        "peak_python_mb": round(peak / 2**20, 1),
    }
    return out


def run(size: str, reps: int) -> dict:
    n = SIZES[size]
    r = random.Random(7)  # noqa: S311 - synthetic data, not security
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        url = f"sqlite:///{Path(d, 'bench.db').as_posix()}"
        command.upgrade(alembic_config(url), "head")
        settings = Settings(
            _env_file=None,
            environment="test",
            database_url=url,
            data_dir=Path(d),
            log_level="WARNING",
            api_tokens=TABLE,
        )
        app = create_app(settings)
        t = time.perf_counter()
        seed(app.state.engine, n, r)
        imported = import_deliveries(app, n, r)
        seed_s = time.perf_counter() - t
        counter = {"n": 0}
        event.listen(
            app.state.engine, "before_cursor_execute", lambda *a, **k: counter.__setitem__("n", counter["n"] + 1)
        )
        res: dict = {"size": size, "config": n, "deliveries_imported": imported, "seed_seconds": round(seed_s, 1)}
        with TestClient(app) as c:
            for name, path in (
                ("vulnerability", "/graph/vulnerability?limit=50"),
                ("demand_anomalies", "/anomalies/demand?limit=100"),
                ("lead_time_anomalies", f"/anomalies/lead-time?limit=100&as_of={NOW.isoformat().replace('+', '%2B')}"),
            ):
                m = measure(c, counter, path, reps)
                body = m.pop("body")
                m["result"] = body.get("network") or body.get("summary")
                res[name] = m
        app.state.engine.dispose()
        return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=7)
    ap.add_argument("--sizes", default="small,medium,large")
    ap.add_argument("--out")
    a = ap.parse_args()
    out = {
        "python": platform.python_version(),
        "machine": platform.processor() or platform.machine(),
        "data": "SYNTHETIC",
        "results": [run(s, a.reps) for s in a.sizes.split(",")],
    }
    text = json.dumps(out, indent=2, default=str)
    print(text)
    if a.out:
        Path(a.out).write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
