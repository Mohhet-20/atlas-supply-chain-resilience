"""Probabilistic stockout simulation inside the inventory analysis and API. Synthetic data only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.inventory import config as icfg
from app.models.enums import SimStatus
from tests import inventory_helpers as inv
from tests import leadtime_helpers as lt
from tests.inventory_helpers import INV, code, findings_of, populate, run_baseline, world


def _conf(sim=None, **kw):
    return icfg.InventoryConfig(as_of=datetime.now(timezone.utc), simulation=sim, **kw)


def _sim(**kw):
    return icfg.SimulationConfig(**({"iterations": 400, "seed": 5} | kw))


def _p1f1(client, w, a):
    return findings_of(client, a.id)[(code(w, "p1"), code(w, "f1"))]


def _deliveries(client, w, deviations_days: list[float]) -> None:
    """Completed deliveries from S1 to F1, each arriving ``deviation`` days after its promise, all well in the past."""
    from app.models.delivery import DeliveryImportKind

    now = datetime.now(timezone.utc).replace(microsecond=0, second=0, minute=0)
    rows = []
    for i, dev in enumerate(deviations_days):
        order = now - timedelta(days=200 - 12 * i)
        promised = order + timedelta(days=10)
        arrive = promised + timedelta(days=dev)
        rows.append({
            "delivery_ref": f"HIST-{i:03d}", "product_code": code(w, "p1"), "destination_facility_code": code(w, "f1"), "supplier_code": code(w, "s1"),
            "quantity": 100.0, "unit": "EA", "order_at": lt.iso(order), "confirmed_at": lt.iso(order + timedelta(hours=2)), "promised_dispatch_at": None,
            "dispatched_at": lt.iso(order + timedelta(days=2)), "original_promised_at": lt.iso(promised), "revised_promised_at": None,
            "arrived_at": lt.iso(arrive), "received_at": lt.iso(arrive + timedelta(hours=1)), "status": "DELIVERED", "transport_mode": "ROAD",
            "observed_at": lt.iso(arrive + timedelta(hours=2)),
        })  # fmt: skip
    lt.do_import(client, DeliveryImportKind.DELIVERIES, lt.csv_bytes(rows))


# ------------------------------------------------------------------ the deterministic result is untouched


def test_without_simulation_nothing_changes(client):
    w = world(client)
    populate(client, w)
    a = run_baseline(client)
    f = _p1f1(client, w, a)
    assert f.simulation is None
    raw = icfg.InventoryConfig(as_of=a.as_of).model_dump(mode="json")
    raw.pop("simulation")
    import hashlib
    import json

    assert (
        icfg.config_hash(icfg.InventoryConfig(as_of=a.as_of))
        == hashlib.sha256(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    )


def test_simulation_sits_beside_an_unchanged_projection(client):
    w = world(client)
    populate(client, w)
    base = _p1f1(client, w, run_baseline(client))
    a = run_baseline(client, _conf(_sim()))
    assert a.status is SimStatus.COMPLETED, (a.error, a.failures)
    f = _p1f1(client, w, a)
    assert (f.status, f.reason, f.confidence) == (base.status, base.reason, base.confidence)
    assert f.projection["series"] == base.projection["series"]
    s = f.simulation
    assert s["status"] == "OK" and s["method"] == "stk-mc-1" and s["label"] == "SIMULATED"
    # constant recorded demand (10/day) and no delivery history: every path is the deterministic path
    assert s["deterministic"]["stockout_within_day"] == base.projection["stockout_within_day"] == 30
    assert s["probability_within_horizon"] == 1.0 and s["risk_class"] == "HIGH"
    assert s["probability_by_window"]["14"]["probability"] == 0.0
    assert {x["day"] for x in s["timing_percentiles"]} == {30}
    assert s["history"]["covered_days"] == 30 and s["history"]["mean_daily"] == 10.0
    assert s["delivery"]["receipts"][0]["delay_source"] == "NONE" and s["varied"] == {"demand": True, "delivery": False}
    assert any(r["rule"] == "THIN_DELIVERY_HISTORY" for r in s["recommendations"])
    assert "calibrated" in s["calibration_note"]


def test_pairs_without_a_projection_or_history_say_why(client):
    w = world(client)
    populate(client, w)
    fs = findings_of(client, run_baseline(client, _conf(_sim(min_history_days=60, history_days=90))).id)
    assert fs[(code(w, "p1"), code(w, "f1"))].simulation["status"] == "INSUFFICIENT_HISTORY"
    assert "Needs 60 covered days" in fs[(code(w, "p1"), code(w, "f1"))].simulation["reason"]
    assert fs[(code(w, "p2"), code(w, "f1"))].simulation["status"] == "NOT_RUN"


def test_supplier_delay_history_drives_receipt_timing(client):
    w = world(client)
    populate(client, w)
    _deliveries(client, w, [0.0, 10.0] * 5)  # on time or ten days late, equally often
    a = run_baseline(client, _conf(_sim(iterations=2000, demand_uncertainty=False)))
    s = _p1f1(client, w, a).simulation
    rec = s["delivery"]["receipts"][0]
    assert rec["delay_source"] == "SUPPLIER" and rec["own_supplier_observations"] == 10
    # 100 on hand, 10/day, 200 due day 5: on time -> out on day 30; ten days late -> arrives day 15, out on day 10
    assert {x["day"] for x in s["stockout_day_histogram"]} == {10, 30}
    assert s["probability_by_window"]["14"]["probability"] == pytest.approx(0.5, abs=0.05)
    assert s["probability_within_horizon"] == 1.0
    assert a.inputs["simulation_deliveries"] == 10


def test_future_deliveries_are_not_used(client):
    w = world(client)
    populate(client, w)
    _deliveries(client, w, [10.0] * 10)
    past = datetime.now(timezone.utc) - timedelta(days=400)  # before every recorded delivery
    a = run_baseline(client, icfg.InventoryConfig(as_of=past, simulation=_sim()))
    assert a.inputs.get("simulation_deliveries") == 0


def test_same_seed_same_result(client):
    w = world(client)
    populate(client, w)
    rows = [
        [code(w, "p1"), code(w, "f2"), "CONSUMPTION", inv.d(i + 1), inv.d(i), [0, 3, 9, 4, 0, 12, 6][i % 7], "EA"]
        for i in range(30, 60)
    ]
    inv.load_demand(client, rows)
    at = datetime.now(timezone.utc)
    a = run_baseline(client, icfg.InventoryConfig(as_of=at, simulation=_sim(history_days=90)))
    b = run_baseline(client, icfg.InventoryConfig(as_of=at, simulation=_sim(history_days=90)))
    fa, fb = findings_of(client, a.id), findings_of(client, b.id)
    assert all(fa[k].simulation == fb[k].simulation for k in fa)
    assert fa[(code(w, "p1"), code(w, "f2"))].simulation["history"]["covered_days"] == 60
    assert icfg.config_hash(a_conf := icfg.InventoryConfig(as_of=at, simulation=_sim())) != icfg.config_hash(
        a_conf.model_copy(update={"simulation": None})
    )


# ------------------------------------------------------------------ validation


def test_config_bounds():
    with pytest.raises(ValidationError):
        icfg.InventoryConfig(horizon_days=365, simulation=icfg.SimulationConfig(iterations=5000))
    with pytest.raises(ValidationError):
        icfg.SimulationConfig(iterations=50)
    with pytest.raises(ValidationError):
        icfg.SimulationConfig(percentiles=[0.0])
    with pytest.raises(ValidationError):
        icfg.SimulationConfig(unknown=1)
    assert 0.5 in icfg.SimulationConfig(percentiles=[0.1, 0.9]).percentiles


# ------------------------------------------------------------------ API


def test_api_runs_and_returns_the_simulation(client):
    w = world(client)
    populate(client, w)
    r = client.post(f"{INV}/analyses", json={"config": {"simulation": {"iterations": 200, "seed": 9}}})
    assert r.status_code in (201, 202), r.text
    aid = r.json()["id"]
    rows = client.get(f"{INV}/analyses/{aid}/findings").json()["items"]
    p1 = next(x for x in rows if x["product_code"] == code(w, "p1") and x["facility_code"] == code(w, "f1"))
    assert p1["simulation_summary"] == {
        "status": "OK",
        "probability_within_horizon": 1.0,
        "risk_class": "HIGH",
        "median_stockout_day": 30,
    }
    det = client.get(f"{INV}/analyses/{aid}/findings/{p1['id']}").json()
    assert det["simulation"]["settings"]["iterations"] == 200 and len(det["simulation"]["inventory_bands"]) == 61
    assert (
        client.post(
            f"{INV}/analyses", json={"config": {"simulation": {"iterations": 5000}, "horizon_days": 365}}
        ).status_code
        == 422
    )
    assert client.post(f"{INV}/analyses", json={"config": {"simulation": {"organization_id": 1}}}).status_code == 422


def test_api_list_shows_no_summary_without_simulation(client):
    w = world(client)
    populate(client, w)
    aid = client.post(f"{INV}/analyses", json={}).json()["id"]
    rows = client.get(f"{INV}/analyses/{aid}/findings").json()["items"]
    assert all(x["simulation_summary"] is None for x in rows)


def test_backtest_endpoint(client):
    w = world(client)
    rows = [
        [
            code(w, "p1"),
            code(w, "f2"),
            "CONSUMPTION",
            inv.d(i + 1),
            inv.d(i),
            [0, 3, 9, 4, 0, 12, 6, 2, 0, 5][i % 10],
            "EA",
        ]
        for i in range(120)
    ]
    inv.load_demand(client, rows)
    q = {
        "product_id": w["p1"]["id"],
        "facility_id": w["f2"]["id"],
        "horizon_days": 14,
        "iterations": 100,
        "max_origins": 5,
    }
    body = client.get(f"{INV}/demand/stockout-backtest", params=q).json()
    assert body["status"] == "OK" and body["origins"] == 5 and body["cases"] == 25
    assert body["validation"] == "SYNTHETIC" and body["data_provenance"] == ["SYNTHETIC_DEMO"]
    assert 0 <= body["brier_score"] <= 1
    short = client.get(f"{INV}/demand/stockout-backtest", params=q | {"facility_id": w["f1"]["id"]}).json()
    assert short["status"] == "INSUFFICIENT_HISTORY" and short["validation"] == "NONE"
    assert client.get(f"{INV}/demand/stockout-backtest", params=q | {"iterations": 5000}).status_code == 422
    assert client.get(f"{INV}/demand/stockout-backtest", params=q | {"product_id": 999999}).status_code == 404


def test_simulation_and_backtest_are_per_organisation(settings, engine):
    from fastapi.testclient import TestClient

    from tests.security_helpers import bearer, make_app, mk_org, mk_user

    with TestClient(make_app(settings, engine)) as c:
        o2 = mk_org(c, "beta")
        mk_user(c, "anna", "reviewer", org_id=1)
        mk_user(c, "beatrice", "editor", org_id=o2)
        c.headers.update(bearer(c, "anna"))
        w = world(c)
        populate(c, w)
        q = {"product_id": w["p1"]["id"], "facility_id": w["f1"]["id"], "iterations": 100}
        assert c.get(f"{INV}/demand/stockout-backtest", params=q).status_code == 200
        other = bearer(c, "beatrice")
        assert c.get(f"{INV}/demand/stockout-backtest", params=q, headers=other).status_code == 404
        aid = c.post(f"{INV}/analyses", json={"config": {"simulation": {"iterations": 100}}}, headers=other).json()[
            "id"
        ]
        theirs = c.get(f"{INV}/analyses/{aid}/findings", headers=other).json()
        assert theirs["total"] == 0 and "Elm Widget" not in str(theirs)
        assert c.get(f"{INV}/demand/stockout-backtest", headers=other).status_code == 422


def test_cancellation_inside_a_simulation_stops_the_run(client, monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy.orm import Session

    from app.inventory import analysis
    from app.scenarios.engine import RunCancelled

    w = world(client)
    populate(client, w)
    monkeypatch.setattr(analysis, "SIM_HEARTBEAT_SECONDS", 0.0)
    calls = []

    def checkpoint():
        calls.append(1)
        if (
            len(calls) > 1
        ):  # the first call is the run's own per-50-pairs check; the next comes from inside a simulation
            raise RunCancelled

    a = SimpleNamespace(as_of=datetime.now(timezone.utc))
    with Session(client.app.state.engine) as s, pytest.raises(RunCancelled):
        analysis.run_analysis(
            s, a, _conf(_sim(iterations=1000)), analysis.InvLimits(), scenario_impact_id=None, checkpoint=checkpoint
        )
    assert len(calls) == 2


def test_simulation_heartbeat_is_throttled():
    from app.inventory import analysis

    calls = []
    stop = analysis._throttled(lambda: calls.append(1))
    for _ in range(10_000):
        stop()
    assert calls == []  # well under a second: no database round-trip
    assert analysis._throttled(None) is None


def test_recency_weighting_through_the_analysis(client):
    w = world(client)
    populate(client, w)
    a = run_baseline(client, _conf(_sim(recency_half_life_days=14)))
    s = _p1f1(client, w, a).simulation
    assert (
        s["status"] == "OK" and s["recency"]["half_life_days"] == 14 and s["settings"]["recency_half_life_days"] == 14
    )
    assert (
        0 < s["recency"]["effective_start_positions"] < s["recency"]["start_positions"] == 24
    )  # 30 covered days, 7-day blocks
    off = icfg.InventoryConfig(as_of=a.as_of, simulation=_sim())
    raw = off.model_dump(mode="json")
    raw["simulation"].pop("recency_half_life_days")
    import hashlib
    import json

    expected = hashlib.sha256(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert icfg.config_hash(off) == expected  # simulations without weighting keep their earlier hash
    with pytest.raises(ValidationError):
        icfg.SimulationConfig(recency_half_life_days=3)
