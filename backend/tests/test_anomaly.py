"""Anomaly detection (``anom-1``): the causal robust scorer and the lead-time and demand endpoints. Synthetic data."""

from __future__ import annotations

import random
from datetime import timedelta

import pytest

from app.anomaly.detect import Params, score_series
from tests import inventory_helpers as inv
from tests import leadtime_helpers as lt

A = "/api/v1/anomalies"


def test_a_spike_after_stable_history_is_flagged_high_with_its_baseline():
    values = [10, 11, 9, 10, 12, 10, 9, 11, 10, 40]
    s = score_series(values, Params(window=30, min_history=8))
    assert [x.status for x in s[:8]] == ["INSUFFICIENT_HISTORY"] * 8
    assert not any(x.anomalous for x in s[:9])
    last = s[-1]
    assert last.anomalous and last.direction == "HIGH" and last.baseline == 10 and last.scale_method == "MAD"
    assert last.z == pytest.approx(0.6745 * 30 / 1)


def test_scoring_is_causal_a_value_never_sees_itself_or_the_future():
    values = [10.0] * 4 + [11.0] * 5 + [100.0]
    base = score_series(values, Params(min_history=8))
    extended = score_series(values + [1000.0, -50.0], Params(min_history=8))
    assert [x.as_dict() for x in base] == [x.as_dict() for x in extended[: len(base)]]


def test_low_values_are_flagged_low():
    s = score_series([20, 21, 19, 20, 22, 20, 19, 21, 20, 2], Params(min_history=8))
    assert s[-1].anomalous and s[-1].direction == "LOW"


def test_zero_mad_falls_back_to_mean_absolute_deviation_then_to_constant():
    mostly_same = [5, 5, 5, 5, 5, 5, 6, 4, 5, 9]  # MAD is 0, mean absolute deviation is not
    s = score_series(mostly_same, Params(min_history=8))[-1]
    assert s.scale_method == "MEAN_ABS_DEV" and s.anomalous and s.z == pytest.approx(4 / ((2 / 9) * 1.2533))
    const = score_series([7] * 8 + [7, 8], Params(min_history=8))
    assert const[8].scale_method == "CONSTANT" and not const[8].anomalous
    assert const[9].anomalous and const[9].z is None and const[9].direction == "HIGH"


def test_intermittent_series_scores_sizes_and_never_flags_zeros():
    # a sparse series: ordinary orders of 4-6 units must not be anomalies against a median of zero
    values = [0, 5, 0, 0, 4, 0, 6, 0, 0, 5, 0, 4, 0, 0, 6, 0, 5, 0, 0, 5, 0, 4, 6, 0, 50]
    s = score_series(values, Params(window=30, min_history=6))
    assert all(x.status == "ZERO_IN_INTERMITTENT" for x in s if x.value == 0 and x.intermittent)
    assert [x.index for x in s if x.anomalous] == [24]
    assert s[-1].intermittent and s[-1].baseline == 5


def test_false_positive_rate_on_normal_noise_is_small():
    """With threshold 3.5 the flag rate on i.i.d. normal data should be well under 1% (theory: about 0.05%)."""
    rng = random.Random(11)  # noqa: S311
    values = [rng.gauss(100, 10) for _ in range(5000)]
    s = [x for x in score_series(values, Params(window=60, min_history=20)) if x.status == "SCORED"]
    rate = sum(x.anomalous for x in s) / len(s)
    assert rate < 0.01


@pytest.mark.parametrize("bad", [(10, 2, 3.5), (5, 8, 3.5), (30, 8, 0.5), (400, 8, 3.5)])
def test_invalid_parameters_are_refused(bad):
    with pytest.raises(ValueError):
        Params(*bad)


def test_empty_series():
    assert score_series([]) == []


# ------------------------------------------------------------------------------------------------------------ API


def test_lead_time_endpoint_finds_an_injected_slow_delivery(client):
    w, cm, rows = lt.load_world_deliveries(client, n=240, special=False)
    # one extra order for S1 (mean ~10 days) that takes 60 days, completed just before the newest recorded delivery
    last = max(lt._dt(r["received_at"]) for r in rows)
    order = last - timedelta(days=65)
    slow = dict(rows[0]) | {
        "delivery_ref": "PO-SLOW", "supplier_code": cm["S1"], "order_at": lt.iso(order),
        "confirmed_at": lt.iso(order + timedelta(hours=3)), "promised_dispatch_at": None,
        "dispatched_at": lt.iso(order + timedelta(days=20)), "original_promised_at": lt.iso(order + timedelta(days=11)),
        "arrived_at": lt.iso(order + timedelta(days=60)), "received_at": lt.iso(order + timedelta(days=60, hours=1)),
        "observed_at": lt.iso(order + timedelta(days=60, hours=2)),
    }  # fmt: skip
    from app.models.delivery import DeliveryImportKind

    batch, _ = lt.do_import(client, DeliveryImportKind.DELIVERIES, lt.csv_bytes([slow]))
    assert batch.rows_accepted == 1, batch.summary
    r = client.get(f"{A}/lead-time", params={"as_of": lt.iso(lt.NOW)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["method_version"] == "anom-1" and body["measure"]["definition"] == "ORDER_TO_RECEIPT"
    top = body["anomalies"][0]
    assert top["delivery_ref"] == "PO-SLOW" and top["direction"] == "HIGH" and top["supplier_id"] == w["S1"]["id"]
    assert body["summary"]["series"] == 3 and body["summary"]["anomalies"] < 10  # the synthetic noise is mostly quiet
    lane = client.get(f"{A}/lead-time", params={"group_by": "lane", "as_of": lt.iso(lt.NOW)}).json()
    assert lane["summary"]["series"] > 3


def test_demand_endpoint_flags_a_spike_and_ignores_adjustments(client):
    w = inv.world(client)
    rows = [[inv.code(w, "p1"), inv.code(w, "f1"), "CONSUMPTION", inv.d(i + 1), inv.d(i), 10 + (i % 3), "EA"]
            for i in range(1, 40)]  # fmt: skip
    rows.append([inv.code(w, "p1"), inv.code(w, "f1"), "CONSUMPTION", inv.d(1), inv.d(0), 95, "EA"])
    rows.append([inv.code(w, "p1"), inv.code(w, "f1"), "ADJUSTMENT", inv.d(1), inv.d(0), -500, "EA"])
    inv.load_demand(client, rows)
    r = client.get(f"{A}/demand")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"]["series"] == 1 and body["series"][0]["kind"] == "CONSUMPTION"
    assert [a["quantity"] if "quantity" in a else a["value"] for a in body["anomalies"]] == [95]
    assert body["anomalies"][0]["product_id"] == w["p1"]["id"] and body["anomalies"][0]["direction"] == "HIGH"
    assert client.get(f"{A}/demand", params={"window": 5, "min_history": 8}).status_code == 422


def test_anomaly_endpoints_require_authentication_when_users_exist(settings, engine):
    from fastapi.testclient import TestClient

    from tests.security_helpers import make_app, mk_user

    with TestClient(make_app(settings, engine)) as c:
        mk_user(c, "anna", "viewer", org_id=1)
        assert c.get(f"{A}/demand").status_code == 401
        assert c.get(f"{A}/lead-time").status_code == 401


def test_anomalies_are_per_organisation(settings, engine):
    from fastapi.testclient import TestClient

    from tests.security_helpers import bearer, make_app, mk_org, mk_user

    with TestClient(make_app(settings, engine)) as c:
        o2 = mk_org(c, "beta")
        mk_user(c, "anna", "reviewer", org_id=1)
        mk_user(c, "beatrice", "viewer", org_id=o2)
        c.headers.update(bearer(c, "anna"))  # organisation 1 creates the data
        w = inv.world(c)
        rows = [[inv.code(w, "p1"), inv.code(w, "f1"), "CONSUMPTION", inv.d(i + 1), inv.d(i), 10 + (i % 3), "EA"]
                for i in range(1, 30)]  # fmt: skip
        rows.append([inv.code(w, "p1"), inv.code(w, "f1"), "CONSUMPTION", inv.d(1), inv.d(0), 95, "EA"])
        inv.load_demand(c, rows)
        mine = c.get(f"{A}/demand").json()
        theirs = c.get(f"{A}/demand", headers=bearer(c, "beatrice"))
        assert mine["summary"]["series"] == 1 and mine["summary"]["anomalies"] == 1
        assert theirs.status_code == 200 and theirs.json()["summary"]["series"] == 0
        assert "Elm Widget" not in theirs.text
        lead = c.get(f"{A}/lead-time", headers=bearer(c, "beatrice")).json()
        assert lead["summary"]["series"] == 0
