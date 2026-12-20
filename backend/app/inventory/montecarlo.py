"""Probabilistic stockout simulation (``stk-mc-1``). Pure functions: no database, no clock.

The deterministic projection (``calc.project_series``) answers "when does stock run out if demand and deliveries behave
exactly as assumed?". This module answers "how likely is a stockout, and when, if demand and receipt timing vary the way
they have varied before?". It resamples the item's own recorded history; it invents no observations.

* Demand: circular block bootstrap over the daily demand of covered days (recorded periods spread evenly over their days).
  Whole blocks of consecutive days are resampled, so runs of zero days (intermittent demand) and short-range
  autocorrelation survive. Every sampled value is a recorded value, so demand is never negative.
* Receipt timing: each counted receipt is shifted by a delay drawn from the completed deliveries of the same supplier
  (actual arrival minus latest promise). With too few, the pooled history of all suppliers is used. With too few there
  too, the receipt arrives on its expected date and the result says so.
* Daily stock follows exactly the deterministic rules: receipts arrive at the start of the day, closing stock is floored
  at zero, a stockout is the first day closing stock reaches zero (day 0 if it is zero already).

Simulated probabilities are model outputs. They are not calibrated unless a backtest on the item's own history says so.
"""

from __future__ import annotations

import bisect
import math
import random
from array import array
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from app.inventory.calc import EPS, DemandObs, norm_unit, project_series, r6

METHOD_VERSION = "stk-mc-1"
LABEL = "SIMULATED"
RISK_CLASSES = (("HIGH", 0.5), ("ELEVATED", 0.2), ("LOW", 0.05), ("MINIMAL", 0.0))
RISK_NOTE = (
    "Risk classes are fixed cut-offs on the simulated probability of a stockout within the horizon (HIGH >= 50%, "
    "ELEVATED >= 20%, LOW >= 5%, otherwise MINIMAL). They are a reading aid, not a validated business rule."
)
DECOMPOSITION_NOTE = (
    "One-at-a-time sensitivity: each variant switches on one source of variation and keeps the other at its "
    "deterministic assumption, using the same random draws. The differences show which source moves the probability "
    "more under this model. They are not a causal attribution and they need not add up to the combined value."
)
CALIBRATION_NOTE = (
    "These probabilities come from resampling this item's own history. They have not been checked against outcomes "
    "for this item unless a backtest is run; treat them as model estimates, not calibrated frequencies."
)


# ------------------------------------------------------------------------------------------------ demand history


def daily_history(
    obs: Sequence[DemandObs], *, kind: str | None, unit: str | None, start: date, end: date
) -> dict[str, Any]:
    """Daily demand on covered days in ``[start, end)``. Uses only periods of ``kind`` that lie wholly inside the window,
    so nothing recorded on or after ``end`` can enter. Each period's quantity is spread evenly over its days (variation
    inside a multi-day period cannot be observed). Days with no record are left out, never read as zero. Adjustments are
    not resampled (they correct totals, they are not dated demand)."""
    out: dict[str, Any] = {"status": "insufficient_history", "kind": kind, "start": start.isoformat(), "end": end.isoformat(), "days": [], "values": [],
                           "covered_days": 0, "periods": 0, "max_period_days": 0, "zero_share": None, "mean": None, "observation_ids": [],
                           "excluded": {"outside_window": 0, "unit_mismatch": 0, "other_kind": 0, "invalid": 0, "negative": 0}}  # fmt: skip
    if kind is None:
        return out
    base = []
    for o in obs:
        if o.period_end <= o.period_start:
            out["excluded"]["invalid"] += 1
        elif o.period_start < start or o.period_end > end:
            out["excluded"]["outside_window"] += 1
        elif o.kind != kind:
            out["excluded"]["other_kind"] += 1
        elif unit and norm_unit(o.unit) != norm_unit(unit):
            out["excluded"]["unit_mismatch"] += 1
        elif o.quantity < 0:
            out["excluded"]["negative"] += 1
        else:
            base.append(o)
    base.sort(key=lambda o: (o.period_start, o.period_end))
    for a, b in zip(base, base[1:], strict=False):
        if b.period_start < a.period_end:
            out["status"] = "conflicting_observations"
            return out
    days: list[date] = []
    vals: list[float] = []
    starts: list[int] = []
    for o in base:
        n = (o.period_end - o.period_start).days
        starts.append(len(vals))
        for i in range(n):
            days.append(o.period_start + timedelta(days=i))
            vals.append(o.quantity / n)
        out["max_period_days"] = max(out["max_period_days"], n)
    out.update(
        days=[d.isoformat() for d in days],
        values=vals,
        period_starts=starts,
        covered_days=len(vals),
        periods=len(base),
        observation_ids=[o.id for o in base],
    )
    if vals:
        out["status"] = "ok"
        out["mean"] = sum(vals) / len(vals)
        out["zero_share"] = sum(1 for v in vals if v <= EPS) / len(vals)
    return out


def block_bootstrap(
    rng: random.Random, hist: Sequence[float], horizon: int, block: int, cum: Sequence[float] | None = None
) -> list[float]:
    """Block bootstrap: concatenate blocks of ``block`` consecutive days.

    Without ``cum`` (the default) each block starts at a uniform position and wraps around the end (circular).
    With ``cum`` (cumulative start weights from ``recency_weights``) the start is drawn in proportion to its weight and
    blocks do not wrap, so a recent block is never completed with the oldest days."""
    n = len(hist)
    block = max(1, min(block, n))
    out: list[float] = []
    while len(out) < horizon:
        if cum is None:
            s = rng.randrange(n)
            out.extend(hist[(s + i) % n] for i in range(min(block, horizon - len(out))))
        else:
            s = min(bisect.bisect_right(cum, rng.random() * cum[-1]), len(cum) - 1)
            out.extend(hist[s + i] for i in range(min(block, horizon - len(out))))
    return out


def recency_weights(ages: Sequence[int], block: int, half_life: float) -> tuple[list[float], float]:
    """Cumulative weights for the non-wrapping block starts 0..n-block, each weighted 0.5 ** (age of the block's newest
    day / half_life), and the effective number of start positions, (sum w)^2 / sum w^2, which says how much history
    the weighting still uses."""
    n = len(ages)
    block = max(1, min(block, n))
    w = [0.5 ** (ages[s + block - 1] / half_life) for s in range(n - block + 1)]
    cum, t = [], 0.0
    for x in w:
        t += x
        cum.append(t)
    return cum, (t * t) / sum(x * x for x in w)


# ------------------------------------------------------------------------------------------------ delivery delays


@dataclass(frozen=True)
class DelayPool:
    source: str  # SUPPLIER | POOLED | NONE
    delays: tuple[int, ...]
    n: int  # completed deliveries of this supplier itself (the pool may be larger when pooled)
    supplier_id: int | None = None


def round_days(x: float) -> int:
    """Nearest whole day, halves away from zero (so +0.5 day late is a day late and -0.5 day early is a day early)."""
    return int(math.copysign(math.floor(abs(x) + 0.5), x))


def delay_pool(supplier_id: int | None, by_supplier: dict[int, list[float]], *, min_n: int) -> DelayPool:
    own = by_supplier.get(supplier_id, []) if supplier_id is not None else []
    if len(own) >= min_n:
        return DelayPool("SUPPLIER", tuple(round_days(x) for x in own), len(own), supplier_id)
    pooled = [x for v in by_supplier.values() for x in v]
    if len(pooled) >= min_n:
        return DelayPool("POOLED", tuple(round_days(x) for x in pooled), len(own), supplier_id)
    return DelayPool("NONE", (), len(own), supplier_id)


# ------------------------------------------------------------------------------------------------ one path


def run_path(
    opening: float,
    demand: Sequence[float],
    by_day: dict[int, float],
    safety_stock: float | None,
    cols: list[array] | None = None,
) -> tuple[int | None, int | None, float, float, float]:
    """One trajectory with the rules of ``calc.project_series``. Returns (stockout day, safety-stock crossing day, unmet
    demand, minimum closing, ending closing). When ``cols`` is given, closing stock of day d is appended to ``cols[d]``."""
    prev = opening if opening > 0 else 0.0
    so = 0 if prev <= EPS else None
    ssd = 0 if safety_stock is not None and prev <= safety_stock + EPS else None
    unmet = 0.0
    mn = prev
    if cols is not None:
        cols[0].append(prev)
    for d in range(1, len(demand) + 1):
        rate = demand[d - 1]
        avail = prev + by_day.get(d, 0.0)
        if avail + EPS >= rate:
            prev = avail - rate if avail > rate else 0.0
        else:
            unmet += rate - avail
            prev = 0.0
        if so is None and prev <= EPS:
            so = d
        if ssd is None and safety_stock is not None and prev <= safety_stock + EPS:
            ssd = d
        if prev < mn:
            mn = prev
        if cols is not None:
            cols[d].append(prev)
    return so, ssd, unmet, mn, prev


def _receipts_by_day(
    receipts: Sequence[dict[str, Any]], shifts: Sequence[int] | None, horizon: int
) -> dict[int, float]:
    by: dict[int, float] = {}
    for i, r in enumerate(receipts):
        d = r["day"] + (shifts[i] if shifts else 0)
        d = max(1, d)  # a delivery cannot be received before the analysis time
        if d <= horizon:
            by[d] = by.get(d, 0.0) + r["quantity"]
    return by


# ------------------------------------------------------------------------------------------------ simulation


@dataclass(frozen=True)
class SimSettings:
    iterations: int
    seed: int
    block_days: int
    demand_uncertainty: bool
    delivery_uncertainty: bool
    windows: tuple[int, ...] = (7, 14, 30)
    percentiles: tuple[float, ...] = (0.1, 0.25, 0.5, 0.75, 0.9)
    min_stockout_events: int = 20
    recency_half_life: float | None = None  # None: every block start equally likely (circular bootstrap)


def _rngs(seed: int, r: int) -> tuple[random.Random, random.Random]:
    # String seeds are hashed with SHA-512 by ``random``, so streams are stable across platforms and runs, and the
    # demand and delay streams of replication r are the same in every variant (common random numbers).
    return random.Random(f"stk:{seed}:{r}:demand"), random.Random(f"stk:{seed}:{r}:delay")


def _sorted_q(s: Sequence[float], q: float) -> float:
    """Type-7 (linear interpolation) quantile of an already-sorted sequence."""
    pos = (len(s) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def timing_percentiles(times: Sequence[int | None], qs: Sequence[float], *, min_events: int) -> list[dict[str, Any]]:
    """Percentiles of the stockout day with right-censoring at the horizon. Paths with no stockout are 'beyond the
    horizon', so the q-th percentile exists only when at least a share q of paths stock out within it. The empirical
    inverse CDF (order statistic ceil(q*n)) is used, so a percentile is always a simulated day, never an interpolation
    across the censoring point. Nothing is reported from fewer than ``min_events`` simulated stockouts."""
    n = len(times)
    ev = sorted(t for t in times if t is not None)
    out = []
    for q in qs:
        k = max(1, math.ceil(q * n - 1e-9))
        if len(ev) < min_events:
            out.append({"q": q, "status": "INSUFFICIENT_EVENTS", "day": None})
        elif k > len(ev):
            out.append({"q": q, "status": "BEYOND_HORIZON", "day": None})
        else:
            out.append({"q": q, "status": "OK", "day": ev[k - 1]})
    return out


def _variant(opening: float, horizon: int, hist: Sequence[float], base_demand: Sequence[float], receipts: Sequence[dict[str, Any]], pools: Sequence[DelayPool],
             ss: float | None, s: SimSettings, *, vary_demand: bool, vary_delivery: bool, keep_bands: bool,
             stop: Callable[[], None] | None = None, cum: Sequence[float] | None = None) -> dict[str, Any]:  # fmt: skip
    cols = [array("d") for _ in range(horizon + 1)] if keep_bands else None
    times: list[int | None] = []
    ss_hits = 0
    unmet: list[float] = []
    mins: list[float] = []
    ends: list[float] = []
    fixed_by_day = _receipts_by_day(receipts, None, horizon)
    for r in range(s.iterations):
        if stop and r % 200 == 0:
            stop()
        drng, lrng = _rngs(s.seed, r)
        dem = block_bootstrap(drng, hist, horizon, s.block_days, cum) if vary_demand else base_demand
        if vary_delivery:
            shifts = [p.delays[lrng.randrange(len(p.delays))] if p.delays else 0 for p in pools]
            by_day = _receipts_by_day(receipts, shifts, horizon)
        else:
            by_day = fixed_by_day
        so, ssd, um, mn, end = run_path(opening, dem, by_day, ss, cols)
        times.append(so)
        ss_hits += ssd is not None
        unmet.append(um)
        mins.append(mn)
        ends.append(end)
    return {"times": times, "ss_hits": ss_hits, "unmet": unmet, "mins": mins, "ends": ends, "cols": cols}


def _p(k: int, n: int) -> dict[str, Any]:
    p = k / n
    return {"probability": r6(p), "count": k, "iterations": n, "standard_error": r6(math.sqrt(p * (1 - p) / n))}


def _risk(p: float) -> str:
    return next(name for name, cut in RISK_CLASSES if p >= cut)


def _dist(vals: list[float]) -> dict[str, Any]:
    s = sorted(vals)
    return {
        "mean": r6(sum(s) / len(s)),
        "p10": r6(_sorted_q(s, 0.1)),
        "p50": r6(_sorted_q(s, 0.5)),
        "p90": r6(_sorted_q(s, 0.9)),
    }


def simulate(*, opening: float, horizon: int, hist: Sequence[float], base_demand: Sequence[float], receipts: Sequence[dict[str, Any]],
             pools: Sequence[DelayPool], safety_stock: float | None, settings: SimSettings, as_of_date: date,
             stop: Callable[[], None] | None = None, ages: Sequence[int] | None = None) -> dict[str, Any]:  # fmt: skip
    """Run the main simulation (every enabled source of variation) and, when both sources are enabled, the two
    one-source variants with the same draws. ``base_demand`` is the deterministic projection's demand series.
    ``ages`` (days before the analysis date of each history value) is needed only for recency weighting."""
    s = settings
    if len(base_demand) != horizon:
        raise ValueError("base_demand must have one value per horizon day")
    vary_d = s.demand_uncertainty and bool(hist)
    vary_l = s.delivery_uncertainty and any(p.delays for p in pools)
    cum, recency = None, None
    if vary_d and s.recency_half_life is not None:
        if ages is None or len(ages) != len(hist):
            raise ValueError("recency weighting needs the age of every history value")
        cum, eff = recency_weights(ages, s.block_days, s.recency_half_life)
        recency = {"half_life_days": s.recency_half_life, "start_positions": len(cum), "effective_start_positions": r6(eff),
                   "note": "Block starts are weighted by the age of the block's newest day (the weight halves every half-life). The effective count says how much of the history still carries weight."}  # fmt: skip
    main = _variant(opening, horizon, hist, base_demand, receipts, pools, safety_stock, s, vary_demand=vary_d, vary_delivery=vary_l, keep_bands=True, stop=stop, cum=cum)  # fmt: skip
    n = s.iterations
    times = main["times"]
    windows = sorted({w for w in s.windows if w <= horizon} | {horizon})
    prob = {str(w): _p(sum(1 for t in times if t is not None and t <= w), n) for w in windows}
    p_h = prob[str(horizon)]["probability"]
    cols = main["cols"]
    bands = []
    for d, c in enumerate(cols):
        sc = sorted(c)
        bands.append({"day": d, "p10": r6(_sorted_q(sc, 0.1)), "p50": r6(_sorted_q(sc, 0.5)), "p90": r6(_sorted_q(sc, 0.9)), "mean": r6(sum(sc) / len(sc))})  # fmt: skip
    pct = timing_percentiles(times, s.percentiles, min_events=s.min_stockout_events)
    for x in pct:
        x["date"] = (as_of_date + timedelta(days=x["day"])).isoformat() if x["day"] is not None else None
    hist_days = [0] * (horizon + 1)
    for t in times:
        if t is not None:
            hist_days[t] += 1
    out: dict[str, Any] = {
        "probability_by_window": prob, "probability_within_horizon": p_h, "probability_no_stockout": r6(1 - p_h),
        "risk_class": _risk(p_h), "risk_note": RISK_NOTE, "timing_percentiles": pct,
        "stockout_day_histogram": [{"day": d, "count": c} for d, c in enumerate(hist_days) if c],
        "inventory_bands": bands, "ending_inventory": _dist(main["ends"]), "minimum_inventory": _dist(main["mins"]),
        "expected_shortage": r6(sum(main["unmet"]) / n), "probability_shortage": _p(sum(1 for u in main["unmet"] if u > EPS), n),
        "probability_below_safety_stock": _p(main["ss_hits"], n) if safety_stock is not None else None,
        "varied": {"demand": vary_d, "delivery": vary_l}, "recency": recency,
    }  # fmt: skip
    if vary_d and vary_l:
        dem_only = _variant(opening, horizon, hist, base_demand, receipts, pools, safety_stock, s, vary_demand=True, vary_delivery=False, keep_bands=False, stop=stop, cum=cum)  # fmt: skip
        del_only = _variant(opening, horizon, hist, base_demand, receipts, pools, safety_stock, s, vary_demand=False, vary_delivery=True, keep_bands=False, stop=stop)  # fmt: skip
        pd_ = sum(1 for t in dem_only["times"] if t is not None) / n
        pl_ = sum(1 for t in del_only["times"] if t is not None) / n
        out["decomposition"] = {
            "demand_only": r6(pd_), "delivery_only": r6(pl_), "combined": p_h,
            "dominant": "DEMAND" if pd_ > pl_ + 0.05 else "DELIVERY" if pl_ > pd_ + 0.05 else "SIMILAR", "note": DECOMPOSITION_NOTE,
        }  # fmt: skip
    else:
        out["decomposition"] = None
    return out


# ------------------------------------------------------------------------------------------------ recommendations


def recommend(sim: dict[str, Any], *, receipts: Sequence[dict[str, Any]], pools: Sequence[DelayPool], lead_time_days: float | None,
              safety_stock: float | None, estimated_safety_stock: float | None, alert_probability: float, unit: str | None) -> list[dict[str, Any]]:  # fmt: skip
    """Rule-based suggestions. Each names the rule, the numbers that triggered it, and stays a suggestion: nothing is
    ordered, changed or sent."""
    recs: list[dict[str, Any]] = []
    p = sim["probability_within_horizon"]
    dec = sim.get("decomposition")
    med = next((x for x in sim["timing_percentiles"] if x["q"] == 0.5), None)

    def add(rule: str, action: str, why: str, **ev: Any) -> None:
        recs.append({"rule": rule, "action": action, "rationale": why, "evidence": ev})

    if p >= alert_probability and dec and dec["dominant"] == "DELIVERY":
        sups = sorted({str(r.get("supplier_id")) for r in receipts if r.get("supplier_id") is not None})
        add("DELIVERY_TIMING_DOMINATES", "Confirm the dates of the counted receipts with the supplier and consider expediting.",
            f"Varying only receipt timing gives {dec['delivery_only']:.0%}; varying only demand gives {dec['demand_only']:.0%}.",
            suppliers=sups, receipts=[r.get("reference") for r in receipts])  # fmt: skip
    if p >= alert_probability and dec and dec["dominant"] == "DEMAND":
        why = f"Varying only demand gives {dec['demand_only']:.0%}; varying only receipt timing gives {dec['delivery_only']:.0%}."
        if (
            safety_stock is not None
            and estimated_safety_stock is not None
            and estimated_safety_stock > safety_stock + EPS
        ):
            why += f" The configured safety stock ({safety_stock:g} {unit or ''}) is below the statistical estimate ({estimated_safety_stock:g})."
        add("DEMAND_VARIABILITY_DOMINATES", "Review the safety stock for this item against its recent demand variability.", why,
            safety_stock=safety_stock, estimated_safety_stock=estimated_safety_stock)  # fmt: skip
    if med and med["status"] == "OK" and lead_time_days is not None and med["day"] <= lead_time_days:
        add("MEDIAN_STOCKOUT_WITHIN_LEAD_TIME", "An order placed today on the policy lead time would likely arrive after the stockout; consider an expedited or alternative source.",
            f"The median simulated stockout is day {med['day']}; the policy lead time is {lead_time_days:g} days.", median_day=med["day"], lead_time_days=lead_time_days)  # fmt: skip
    elif p >= alert_probability and lead_time_days is not None:
        add("RISK_ABOVE_ALERT", "Review whether a replenishment order is needed now.",
            f"The simulated probability of a stockout within the horizon is {p:.0%}, at or above the alert level of {alert_probability:.0%}.",
            probability=p, alert_probability=alert_probability)  # fmt: skip
    sb = sim.get("probability_below_safety_stock")
    if sb and sb["probability"] >= 0.5:
        add("SAFETY_STOCK_LIKELY_USED", "Expect to draw on safety stock; check the next receipt is on track.",
            f"{sb['probability']:.0%} of simulated paths fall to or below the safety stock within the horizon.", probability=sb["probability"])  # fmt: skip
    thin = [pl for pl in pools if pl.source != "SUPPLIER"]
    if thin:
        add("THIN_DELIVERY_HISTORY", "Record more completed deliveries for the supplier(s) involved.",
            "Some receipts use the pooled history of all suppliers or no delay at all, because the supplier has too few completed deliveries.",
            receipts=[{"supplier_id": pl.supplier_id, "source": pl.source, "own_observations": pl.n} for pl in thin])  # fmt: skip
    if not recs and p < 0.05:
        add(
            "NO_ACTION_INDICATED",
            "No action indicated by the simulation.",
            f"The simulated probability of a stockout within the horizon is {p:.1%}.",
        )
    return recs


def explain(sim: dict[str, Any], *, horizon: int, det_day: int | None, iterations: int) -> str:
    p = sim["probability_within_horizon"]
    parts = [f"In {iterations} simulated paths, {p:.0%} ran out of stock within {horizon} days ({sim['risk_class']})."]
    med = next((x for x in sim["timing_percentiles"] if x["q"] == 0.5), None)
    if med and med["status"] == "OK":
        parts.append(f"The median simulated stockout is on day {med['day']} ({med['date']}).")
    elif med and med["status"] == "BEYOND_HORIZON":
        parts.append("Fewer than half of the paths stock out, so the median stockout falls beyond the horizon.")
    if det_day is None:
        parts.append("The deterministic projection shows no stockout within the horizon.")
    else:
        parts.append(f"The deterministic projection shows a stockout on day {det_day}.")
    dec = sim.get("decomposition")
    if dec:
        parts.append(
            f"Varying demand alone gives {dec['demand_only']:.0%}; varying receipt timing alone gives {dec['delivery_only']:.0%}."
        )
    return " ".join(parts)


# ------------------------------------------------------------------------------------------------ backtest


def backtest(hist: dict[str, Any], *, horizon: int, cover_days: Sequence[float], iterations: int, seed: int, block_days: int,
             min_history_days: int, step_days: int, max_origins: int, recency_half_life: float | None = None) -> dict[str, Any]:  # fmt: skip
    """Rolling-origin backtest of the demand model only. At each origin the simulation sees only covered days before
    the origin; the realised demand of the next ``horizon`` days (which must all be covered) is then replayed from the
    same opening stock. Opening stock is ``cover_days`` x the mean daily demand known at the origin; there are no
    receipts, so receipt timing is not tested. Scores: Brier score of the simulated probability, Brier score of the
    deterministic 0/1 projection at the same origins (same information), and reliability bins."""
    days = [date.fromisoformat(x) for x in hist["days"]]
    vals = hist["values"]
    # An origin must be the first day of a recorded period: a period straddling the origin is only known at its end,
    # so its spread daily values would carry future information into the past.
    starts = set(hist.get("period_starts", []))
    origins, last = [], None
    for i in range(min_history_days, len(days) - horizon + 1):
        if (
            i in starts
            and (days[i + horizon - 1] - days[i]).days == horizon - 1
            and (last is None or (days[i] - days[last]).days >= step_days)
        ):
            origins.append(i)
            last = i
    origins = origins[-max_origins:]
    s = SimSettings(
        iterations=iterations,
        seed=seed,
        block_days=block_days,
        demand_uncertainty=True,
        delivery_uncertainty=False,
        recency_half_life=recency_half_life,
    )
    cases = []
    for i in origins:
        past = vals[:i]
        mean = sum(past) / len(past)
        if mean <= EPS:
            continue
        future = vals[i : i + horizon]
        for c in cover_days:
            opening = c * mean
            ages = [(days[i] - d).days for d in days[:i]] if recency_half_life is not None else None
            sim = simulate(opening=opening, horizon=horizon, hist=past, base_demand=[mean] * horizon, receipts=[], pools=[], safety_stock=None, settings=s, as_of_date=days[i], ages=ages)  # fmt: skip
            actual = project_series(opening, list(future), [], {})["stockout_within_day"] is not None
            det = project_series(opening, [mean] * horizon, [], {})["stockout_within_day"] is not None
            cases.append({"origin": days[i].isoformat(), "cover_days": c, "probability": sim["probability_within_horizon"], "deterministic": det, "outcome": actual})  # fmt: skip
    res: dict[str, Any] = {"method": METHOD_VERSION, "scope": "demand model only; no receipts", "horizon_days": horizon, "origins": len({c["origin"] for c in cases}),
                           "cases": len(cases), "cover_days": list(cover_days), "iterations": iterations, "seed": seed, "recency_half_life_days": recency_half_life}  # fmt: skip
    if not cases:
        res.update(
            status="INSUFFICIENT_HISTORY",
            note=f"Needs at least {min_history_days} covered days before an origin and {horizon} consecutive covered days after it.",
        )
        return res
    n = len(cases)
    brier = sum((c["probability"] - c["outcome"]) ** 2 for c in cases) / n
    brier_det = sum((float(c["deterministic"]) - c["outcome"]) ** 2 for c in cases) / n
    bins = []
    for lo in (0.0, 0.1, 0.3, 0.5, 0.7, 0.9):
        hi = {0.0: 0.1, 0.1: 0.3, 0.3: 0.5, 0.5: 0.7, 0.7: 0.9, 0.9: 1.0001}[lo]
        b = [c for c in cases if lo <= c["probability"] < hi]
        if b:
            bins.append({"from": lo, "to": min(hi, 1.0), "cases": len(b), "mean_probability": r6(sum(c["probability"] for c in b) / len(b)), "observed_frequency": r6(sum(c["outcome"] for c in b) / len(b))})  # fmt: skip
    res.update(status="OK", brier_score=r6(brier), brier_score_deterministic=r6(brier_det), base_rate=r6(sum(c["outcome"] for c in cases) / n),
               reliability=bins, case_list=cases[:500],
               note="Cases from neighbouring origins overlap in time and are not independent; with few cases the scores are noisy. Calibration holds for this item's demand history only.")  # fmt: skip
    return res
