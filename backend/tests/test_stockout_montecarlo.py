"""Probabilistic stockout simulation (stk-mc-1): pure-function tests. Every number here is invented."""

from __future__ import annotations

import math
import random
from datetime import date, timedelta

import pytest

from app.inventory import calc
from app.inventory import montecarlo as mc
from app.inventory.calc import DemandObs

D0 = date(2026, 1, 1)


def _s(**kw):
    base = {"iterations": 2000, "seed": 3, "block_days": 1, "demand_uncertainty": True, "delivery_uncertainty": True}
    return mc.SimSettings(**(base | kw))


def _sim(**kw):
    args = {
        "opening": 10.0,
        "horizon": 10,
        "hist": [1.0],
        "base_demand": None,
        "receipts": [],
        "pools": [],
        "safety_stock": None,
        "settings": _s(),
        "as_of_date": D0,
    }
    args |= kw
    if args["base_demand"] is None:
        args["base_demand"] = (
            [sum(args["hist"]) / len(args["hist"])] * args["horizon"] if args["hist"] else [0.0] * args["horizon"]
        )
    return mc.simulate(**args)


def _binom_tail(n: int, k: int, p: float = 0.5) -> float:
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


# ------------------------------------------------------------------ one path equals the deterministic projection


@pytest.mark.parametrize("seed", range(300))
def test_run_path_matches_project_series(seed):
    r = random.Random(seed)
    h = r.randint(1, 40)
    opening = r.choice([0.0, -3.0, r.uniform(0, 60), float(r.randint(0, 30))])
    demand = [r.choice([0.0, 0.0, r.uniform(0, 8), float(r.randint(0, 5))]) for _ in range(h)]
    receipts = [{"day": r.randint(1, h + 3), "quantity": r.uniform(0.5, 40)} for _ in range(r.randint(0, 3))]
    ss = r.choice([None, 0.0, r.uniform(0, 20)])
    ref = calc.project_series(opening, demand, receipts, {"safety_stock": ss})
    by_day = mc._receipts_by_day(receipts, None, h)
    cols = [mc.array("d") for _ in range(h + 1)]
    so, ssd, unmet, mn, end = mc.run_path(opening, demand, by_day, ss, cols)
    assert so == ref["stockout_within_day"]
    assert ssd == (ref["crossings"].get("safety_stock") if ss is not None else None)
    assert calc.r6(unmet) == ref["unfilled_demand"]
    assert calc.r6(mn) == ref["min_closing"]
    assert [calc.r6(c[0]) for c in cols] == ref["series"]
    assert calc.r6(end) == ref["series"][-1]


# ------------------------------------------------------------------ demand history and sampling


def _o(i, start, days, q, kind="CONSUMPTION", unit="EA"):
    return DemandObs(i, start, start + timedelta(days=days), q, unit, kind)


def test_daily_history_uses_only_periods_wholly_before_end():
    end = D0 + timedelta(days=10)
    obs = [
        _o(1, D0, 1, 5),
        _o(2, D0 + timedelta(days=9), 2, 99),
        _o(3, end, 1, 77),
    ]  # 2 straddles the end, 3 is after it
    h = mc.daily_history(obs, kind="CONSUMPTION", unit="EA", start=D0, end=end)
    assert h["values"] == [5.0] and h["observation_ids"] == [1]
    assert h["excluded"]["outside_window"] == 2


def test_daily_history_spreads_periods_and_leaves_gaps_out():
    obs = [
        _o(1, D0, 4, 8),
        _o(2, D0 + timedelta(days=10), 1, 0),
        _o(3, D0, 1, 3, kind="ADJUSTMENT"),
        _o(4, D0 + timedelta(days=20), 1, 4, unit="KG"),
        _o(5, D0 + timedelta(days=21), 1, -1),
    ]
    h = mc.daily_history(obs, kind="CONSUMPTION", unit="EA", start=D0, end=D0 + timedelta(days=30))
    assert h["values"] == [2.0, 2.0, 2.0, 2.0, 0.0]  # 6 unrecorded days between are not zeros
    assert h["covered_days"] == 5 and h["max_period_days"] == 4 and h["period_starts"] == [0, 4]
    assert h["excluded"] == {"outside_window": 0, "unit_mismatch": 1, "other_kind": 1, "invalid": 0, "negative": 1}
    assert h["zero_share"] == pytest.approx(0.2)


def test_daily_history_refuses_overlapping_periods():
    h = mc.daily_history(
        [_o(1, D0, 3, 3), _o(2, D0 + timedelta(days=1), 3, 3)],
        kind="CONSUMPTION",
        unit="EA",
        start=D0,
        end=D0 + timedelta(days=10),
    )
    assert h["status"] == "conflicting_observations" and h["values"] == []


def test_daily_history_without_kind_is_insufficient():
    assert mc.daily_history([], kind=None, unit="EA", start=D0, end=D0)["status"] == "insufficient_history"


def test_block_bootstrap_keeps_recorded_values_and_blocks():
    hist = [float(i) for i in range(10)]
    out = mc.block_bootstrap(random.Random(1), hist, 50, 5)
    assert len(out) == 50 and set(out) <= set(hist) and min(out) >= 0
    for b in range(0, 50, 5):  # every block is a run of consecutive (circular) days
        assert all((out[b + i + 1] - out[b + i]) % 10 == 1 for i in range(4))
    assert mc.block_bootstrap(random.Random(1), hist, 50, 5) == out


def test_block_longer_than_history_is_capped():
    out = mc.block_bootstrap(random.Random(2), [1.0, 2.0], 7, 28)
    assert len(out) == 7 and set(out) <= {1.0, 2.0}


def test_intermittent_history_keeps_its_zero_share():
    hist = [0.0] * 8 + [5.0] * 2
    out = mc.block_bootstrap(random.Random(4), hist, 20000, 7)
    assert sum(1 for v in out if v == 0) / len(out) == pytest.approx(0.8, abs=0.02)


# ------------------------------------------------------------------ delays


def test_round_days_halves_away_from_zero():
    assert [mc.round_days(x) for x in (0.49, 0.5, 1.5, -0.5, -1.49, -2.5)] == [0, 1, 2, -1, -1, -3]


def test_delay_pool_falls_back_supplier_then_pooled_then_none():
    by = {1: [1.0] * 8, 2: [2.0] * 3}
    assert mc.delay_pool(1, by, min_n=8).source == "SUPPLIER"
    p = mc.delay_pool(2, by, min_n=8)
    assert p.source == "POOLED" and p.n == 3 and len(p.delays) == 11
    assert mc.delay_pool(None, by, min_n=8).source == "POOLED"
    n = mc.delay_pool(2, by, min_n=20)
    assert n.source == "NONE" and n.delays == ()


# ------------------------------------------------------------------ censored timing percentiles


def test_timing_percentiles_are_censored_at_the_horizon():
    times = [1] * 30 + [5] * 30 + [None] * 40  # 60% stock out
    pct = {x["q"]: x for x in mc.timing_percentiles(times, (0.1, 0.25, 0.5, 0.75, 0.9), min_events=20)}
    assert pct[0.1]["day"] == 1 and pct[0.25]["day"] == 1 and pct[0.5]["day"] == 5
    assert pct[0.75]["status"] == "BEYOND_HORIZON" and pct[0.75]["day"] is None
    assert pct[0.9]["status"] == "BEYOND_HORIZON"


def test_timing_percentiles_need_enough_events():
    pct = mc.timing_percentiles([3] * 19 + [None] * 1, (0.5,), min_events=20)
    assert pct[0]["status"] == "INSUFFICIENT_EVENTS" and pct[0]["day"] is None


def test_timing_percentile_boundary_uses_order_statistic():
    times = [2, 4, None, None]
    assert mc.timing_percentiles(times, (0.5,), min_events=1)[0]["day"] == 4  # ceil(0.5*4)=2nd value
    assert mc.timing_percentiles(times, (0.51,), min_events=1)[0]["status"] == "BEYOND_HORIZON"


# ------------------------------------------------------------------ simulation: analytic checks


def test_bernoulli_demand_matches_binomial_tail():
    # each day demand is 0 or 1 with probability 1/2 (block 1); stock 5 runs out within 10 days iff >= 5 units are demanded
    res = _sim(opening=5.0, hist=[0.0, 1.0], settings=_s(iterations=5000, delivery_uncertainty=False))
    exact = _binom_tail(10, 5)
    se = math.sqrt(exact * (1 - exact) / 5000)
    assert abs(res["probability_within_horizon"] - exact) < 4 * se
    assert abs(res["probability_by_window"]["7"]["probability"] - _binom_tail(7, 5)) < 4 * se


def test_constant_history_reproduces_the_deterministic_answer():
    res = _sim(opening=10.0, hist=[2.0])
    assert res["probability_within_horizon"] == 1.0
    assert all(x["day"] == 5 for x in res["timing_percentiles"])
    res2 = _sim(opening=100.0, hist=[2.0])
    assert res2["probability_within_horizon"] == 0.0 and res2["risk_class"] == "MINIMAL"
    assert all(x["status"] == "INSUFFICIENT_EVENTS" for x in res2["timing_percentiles"])


def test_delivery_delay_distribution_is_applied():
    # 1/day, stock 5; 100 units expected on day 4. On time (delay 0) no stockout; 3 days late -> out on day 5
    pool = mc.DelayPool("SUPPLIER", (0, 3), 10, 1)
    res = _sim(
        opening=5.0,
        hist=[1.0],
        receipts=[{"day": 4, "quantity": 100.0, "supplier_id": 1}],
        pools=[pool],
        settings=_s(iterations=4000, demand_uncertainty=False),
    )
    p = res["probability_within_horizon"]
    assert abs(p - 0.5) < 4 * math.sqrt(0.25 / 4000)
    assert {x["day"] for x in res["stockout_day_histogram"]} == {5}
    assert res["varied"] == {"demand": False, "delivery": True} and res["decomposition"] is None


def test_receipt_delayed_beyond_horizon_is_not_counted_and_never_early_before_day_one():
    pool = mc.DelayPool("SUPPLIER", (50,), 10, 1)
    res = _sim(
        opening=5.0,
        hist=[1.0],
        receipts=[{"day": 4, "quantity": 100.0}],
        pools=[pool],
        settings=_s(iterations=200, demand_uncertainty=False),
    )
    assert res["probability_within_horizon"] == 1.0
    early = mc.DelayPool("SUPPLIER", (-9,), 10, 1)
    res = _sim(
        opening=0.5,
        hist=[1.0],
        receipts=[{"day": 4, "quantity": 100.0}],
        pools=[early],
        settings=_s(iterations=200, demand_uncertainty=False),
    )
    assert res["probability_within_horizon"] == 0.0  # lands on day 1, before day 1's demand


def test_already_out_of_stock_is_day_zero():
    res = _sim(opening=0.0, hist=[1.0, 0.0])
    assert res["probability_within_horizon"] == 1.0 and res["timing_percentiles"][0]["day"] == 0
    assert res["timing_percentiles"][0]["date"] == D0.isoformat()


# ------------------------------------------------------------------ simulation: properties


def test_reproducible_with_a_seed_and_different_without_it():
    kw = {"opening": 6.0, "hist": [0.0, 0.0, 1.0, 3.0]}
    a = _sim(**kw, settings=_s(seed=11, iterations=500))
    b = _sim(**kw, settings=_s(seed=11, iterations=500))
    c = _sim(**kw, settings=_s(seed=12, iterations=500))
    assert a == b
    assert a["inventory_bands"] != c["inventory_bands"]


def test_metric_invariants():
    pool = mc.DelayPool("SUPPLIER", (-2, 0, 0, 1, 4, 9), 6, 1)
    res = _sim(
        opening=12.0,
        horizon=40,
        hist=[0, 0, 1, 2, 0, 5, 1, 0, 3],
        receipts=[{"day": 8, "quantity": 20.0}, {"day": 20, "quantity": 15.0}],
        pools=[pool, pool],
        safety_stock=4.0,
        settings=_s(iterations=1500, block_days=3),
    )
    probs = [res["probability_by_window"][k]["probability"] for k in ("7", "14", "30", "40")]
    assert probs == sorted(probs)
    assert res["probability_within_horizon"] == probs[-1]
    assert res["probability_no_stockout"] == pytest.approx(1 - probs[-1])
    for b in res["inventory_bands"]:
        assert 0 <= b["p10"] <= b["p50"] <= b["p90"]
    assert res["inventory_bands"][0]["p50"] == 12.0
    days = [x["day"] for x in res["timing_percentiles"] if x["day"] is not None]
    assert days == sorted(days)
    assert res["probability_below_safety_stock"]["probability"] >= res["probability_within_horizon"]
    assert res["minimum_inventory"]["mean"] <= res["ending_inventory"]["mean"]
    assert res["expected_shortage"] >= 0
    assert sum(x["count"] for x in res["stockout_day_histogram"]) == res["probability_by_window"]["40"]["count"]
    dec = res["decomposition"]
    assert dec is not None and dec["combined"] == res["probability_within_horizon"]
    assert 0 <= dec["demand_only"] <= 1 and 0 <= dec["delivery_only"] <= 1


def test_standard_error_is_binomial():
    res = _sim(opening=5.0, hist=[0.0, 1.0], settings=_s(iterations=1000, delivery_uncertainty=False))
    blk = res["probability_by_window"]["10"]
    p = blk["probability"]
    assert blk["standard_error"] == pytest.approx(math.sqrt(p * (1 - p) / 1000), abs=1e-6)


def test_disabled_demand_uncertainty_uses_base_demand():
    res = _sim(opening=10.0, hist=[0.0, 100.0], base_demand=[1.0] * 10, settings=_s(demand_uncertainty=False))
    assert res["probability_within_horizon"] == 1.0 and res["varied"]["demand"] is False
    assert {x["day"] for x in res["stockout_day_histogram"]} == {10}


def test_base_demand_must_cover_the_horizon():
    with pytest.raises(ValueError):
        _sim(base_demand=[1.0])


def test_windows_beyond_horizon_are_dropped():
    res = _sim(horizon=10, settings=_s(windows=(7, 14, 30), iterations=100))
    assert set(res["probability_by_window"]) == {"7", "10"}


# ------------------------------------------------------------------ recommendations and explanation


def _rec(sim, **kw):
    args = {
        "receipts": [],
        "pools": [],
        "lead_time_days": None,
        "safety_stock": None,
        "estimated_safety_stock": None,
        "alert_probability": 0.2,
        "unit": "EA",
    } | kw
    return {r["rule"]: r for r in mc.recommend(sim, **args)}


def test_recommendations_follow_the_dominant_source():
    base = {
        "probability_within_horizon": 0.6,
        "timing_percentiles": [{"q": 0.5, "status": "OK", "day": 4}],
        "probability_below_safety_stock": {"probability": 0.9},
    }
    r = _rec(
        base | {"decomposition": {"demand_only": 0.1, "delivery_only": 0.55, "dominant": "DELIVERY"}},
        receipts=[{"supplier_id": 7, "reference": "PO-1"}],
        lead_time_days=10,
    )
    assert {"DELIVERY_TIMING_DOMINATES", "MEDIAN_STOCKOUT_WITHIN_LEAD_TIME", "SAFETY_STOCK_LIKELY_USED"} <= set(r)
    assert r["DELIVERY_TIMING_DOMINATES"]["evidence"]["suppliers"] == ["7"]
    r = _rec(
        base | {"decomposition": {"demand_only": 0.5, "delivery_only": 0.1, "dominant": "DEMAND"}},
        safety_stock=5.0,
        estimated_safety_stock=9.0,
        lead_time_days=2,
    )
    assert (
        "DEMAND_VARIABILITY_DOMINATES" in r
        and "below the statistical estimate" in r["DEMAND_VARIABILITY_DOMINATES"]["rationale"]
    )
    assert "RISK_ABOVE_ALERT" in r and "MEDIAN_STOCKOUT_WITHIN_LEAD_TIME" not in r


def test_low_risk_says_no_action_and_thin_history_is_flagged():
    low = {
        "probability_within_horizon": 0.01,
        "timing_percentiles": [{"q": 0.5, "status": "BEYOND_HORIZON", "day": None}],
        "probability_below_safety_stock": None,
        "decomposition": None,
    }
    assert set(_rec(low)) == {"NO_ACTION_INDICATED"}
    r = _rec(low, pools=[mc.DelayPool("POOLED", (1,), 2, 5)])
    assert set(r) == {"THIN_DELIVERY_HISTORY"}


def test_explanation_states_both_views():
    res = _sim(opening=5.0, hist=[0.0, 1.0], settings=_s(iterations=500, delivery_uncertainty=False))
    txt = mc.explain(res, horizon=10, det_day=None, iterations=500)
    assert "500 simulated paths" in txt and "deterministic projection shows no stockout" in txt


# ------------------------------------------------------------------ backtest


def _hist(vals, start=D0):
    obs = [_o(i + 1, start + timedelta(days=i), 1, v) for i, v in enumerate(vals)]
    return mc.daily_history(obs, kind="CONSUMPTION", unit="EA", start=start, end=start + timedelta(days=len(vals)))


def test_backtest_scores_and_never_reads_the_future():
    r = random.Random(5)
    vals = [float(r.choice([0, 0, 1, 2, 5])) for _ in range(150)]
    h = _hist(vals)
    kw = {
        "horizon": 14,
        "cover_days": [7.0, 14.0, 21.0],
        "iterations": 200,
        "seed": 1,
        "block_days": 7,
        "min_history_days": 28,
        "step_days": 14,
        "max_origins": 10,
    }
    res = mc.backtest(h, **kw)
    assert res["status"] == "OK" and res["cases"] == 24 and res["origins"] == 8  # origins on days 28, 42, ..., 126
    assert 0 <= res["brier_score"] <= 1 and 0 <= res["brier_score_deterministic"] <= 1
    assert sum(b["cases"] for b in res["reliability"]) == 24
    # changing demand after an origin must not change the probability issued at that origin
    first = res["case_list"][0]
    cut = (date.fromisoformat(first["origin"]) - D0).days
    altered = _hist(vals[:cut] + [99.0] * (len(vals) - cut))
    res2 = mc.backtest(altered, **kw)
    same = [c for c in res2["case_list"] if c["origin"] == first["origin"]]
    assert [c["probability"] for c in same] == [
        c["probability"] for c in res["case_list"] if c["origin"] == first["origin"]
    ]


def test_backtest_origins_sit_on_period_boundaries():
    obs = [_o(i + 1, D0 + timedelta(days=7 * i), 7, 7.0) for i in range(20)]  # weekly periods
    h = mc.daily_history(obs, kind="CONSUMPTION", unit="EA", start=D0, end=D0 + timedelta(days=140))
    res = mc.backtest(
        h,
        horizon=14,
        cover_days=[10.0],
        iterations=100,
        seed=1,
        block_days=7,
        min_history_days=28,
        step_days=1,
        max_origins=26,
    )
    assert res["status"] == "OK"
    assert all((date.fromisoformat(c["origin"]) - D0).days % 7 == 0 for c in res["case_list"])


def test_backtest_needs_history():
    res = mc.backtest(
        _hist([1.0] * 20),
        horizon=14,
        cover_days=[7.0],
        iterations=100,
        seed=1,
        block_days=7,
        min_history_days=28,
        step_days=7,
        max_origins=10,
    )
    assert res["status"] == "INSUFFICIENT_HISTORY" and res["cases"] == 0


# ------------------------------------------------------------------ recency weighting


def test_recency_weights_favour_recent_blocks():
    ages = list(range(59, -1, -1))  # oldest first, newest is 0 days old
    cum, eff = mc.recency_weights(ages, 7, 14)
    w = [cum[0]] + [b - a for a, b in zip(cum, cum[1:], strict=False)]
    assert len(w) == 54 and w == sorted(w) and w[-1] == pytest.approx(1.0)
    assert w[-15] == pytest.approx(0.5, rel=1e-9)  # 14 days older: half the weight
    assert 1 < eff < 54
    _, eff_flat = mc.recency_weights(ages, 7, 1e9)
    assert eff_flat == pytest.approx(54, rel=1e-6)  # an enormous half-life is the unweighted, non-wrapping bootstrap


def test_weighted_bootstrap_never_wraps_and_leans_recent():
    hist = [float(i) for i in range(60)]  # a ramp: recent values are larger
    cum, _ = mc.recency_weights(list(range(59, -1, -1)), 7, 10)
    out = mc.block_bootstrap(random.Random(3), hist, 7000, 7, cum)
    for b in range(0, 7000, 7):
        assert all(out[b + i + 1] - out[b + i] == 1 for i in range(6))  # consecutive, never 59 -> 0
    plain = mc.block_bootstrap(random.Random(3), hist, 7000, 7)
    w = [cum[0]] + [b - a for a, b in zip(cum, cum[1:], strict=False)]
    expected = sum(wi * (st + 3) for st, wi in enumerate(w)) / sum(w)  # mean of a block starting at st is st + 3
    assert expected == pytest.approx(43.377, abs=1e-3)
    assert sum(out) / len(out) == pytest.approx(expected, abs=0.5)
    assert sum(plain) / len(plain) == pytest.approx(29.5, abs=1.0)  # unweighted: every day equally likely


def test_recency_needs_ages_and_reports_its_strength():
    s = _s(iterations=200, delivery_uncertainty=False, block_days=7, recency_half_life=14)
    hist = [float(i % 5) for i in range(60)]
    with pytest.raises(ValueError, match="age"):
        _sim(hist=hist, settings=s)
    res = _sim(hist=hist, settings=s, ages=list(range(59, -1, -1)))
    assert res["recency"]["half_life_days"] == 14 and res["recency"]["start_positions"] == 54
    assert res["recency"]["effective_start_positions"] < 54
    assert _sim(hist=hist, settings=_s(iterations=200))["recency"] is None


def test_recency_raises_risk_on_rising_demand():
    hist = [5.0 + i / 6 for i in range(90)]  # 5/day rising to ~20/day
    ages = list(range(89, -1, -1))
    kw = {"opening": 200.0, "horizon": 14, "hist": hist, "base_demand": [12.5] * 14}
    plain = _sim(**kw, settings=_s(iterations=500, delivery_uncertainty=False, block_days=7))
    recent = _sim(
        **kw, settings=_s(iterations=500, delivery_uncertainty=False, block_days=7, recency_half_life=14), ages=ages
    )
    assert recent["probability_within_horizon"] > plain["probability_within_horizon"] + 0.3


def test_backtest_prefers_recency_weighting_when_demand_shifts():
    r = random.Random(1)
    vals = [float(max(0, round(r.gauss(6 if i < 200 else 14, 3)))) for i in range(300)]  # a step change in level
    kw = {
        "horizon": 14,
        "cover_days": [7.0, 14.0, 21.0],
        "iterations": 200,
        "seed": 1,
        "block_days": 7,
        "min_history_days": 90,
        "step_days": 7,
        "max_origins": 26,
    }
    plain = mc.backtest(_hist(vals), **kw)
    recent = mc.backtest(_hist(vals), **kw, recency_half_life=14)
    assert recent["recency_half_life_days"] == 14 and plain["recency_half_life_days"] is None
    assert recent["brier_score"] < plain["brier_score"] - 0.05
