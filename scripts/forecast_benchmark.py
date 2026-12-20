"""Reproducible forecast benchmark on SYNTHETIC series (seeded). Not evidence about real demand or about any model's general
superiority: every figure is for the invented series below. Usage: python scripts/forecast_benchmark.py [--json]"""

from __future__ import annotations

import json
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.forecast import backtest as bt  # noqa: E402
from app.forecast.config import ForecastConfig, ForecastLimits  # noqa: E402
from app.forecast.models import run_model  # noqa: E402
from app.forecast.pipeline import run_pipeline  # noqa: E402
from app.forecast.prep import RawObs  # noqa: E402

D0 = date(2026, 1, 5)
SHAPE = [0.6, 0.7, 0.8, 0.9, 1.0, 1.9, 2.1]


def make(kind: str, n: int, seed: int) -> list[float]:
    r = random.Random(seed)
    if kind == "stable":
        return [50 + r.gauss(0, 2) for _ in range(n)]
    if kind == "trend":
        return [20 + 0.4 * i + r.gauss(0, 2) for i in range(n)]
    if kind == "seasonal":
        return [100 * SHAPE[i % 7] + r.gauss(0, 3) for i in range(n)]
    return [float(r.choice([3, 5, 8])) if r.random() < 0.3 else 0.0 for _ in range(n)]


def intermittent(kind: str, n: int, r: random.Random) -> list[float]:
    """Intermittent profiles for comparing Croston/SBA with TSB (sizes 3, 5 or 8 when demand occurs)."""
    if kind == "stationary":
        return [float(r.choice([3, 5, 8])) if r.random() < 0.3 else 0.0 for _ in range(n)]
    if kind == "obsolescence":  # sells for the first 70% of the history, then never again
        return [float(r.choice([3, 5, 8])) if i < 0.7 * n and r.random() < 0.3 else 0.0 for i in range(n)]
    return [float(r.choice([3, 5, 8])) if r.random() < 0.4 - 0.35 * i / n else 0.0 for i in range(n)]  # fading


def intermittent_comparison(seeds: int = 30) -> list[dict]:
    """Out-of-sample (rolling-origin) MAE of croston_sba and tsb from the platform's own backtest, per profile."""
    out = []
    for kind in ("stationary", "obsolescence", "fading"):
        mae: dict[str, list[float]] = {"croston_sba": [], "tsb": []}
        selected: dict[str, int] = {}
        for seed in range(seeds):
            cfg = ForecastConfig(horizon=14, n_folds=6, lookback_periods=180, candidates=["naive", "historical_mean", "croston_sba", "tsb"])  # fmt: skip
            res = run_pipeline(obs(intermittent(kind, 180, random.Random(seed))), cfg, ForecastLimits())
            ev = res.get("evaluation", {})
            vals = {k: ev.get(k, {}).get("overall", {}).get("mae", {}).get("value") for k in mae}
            if None in vals.values():
                continue
            for k, v in vals.items():
                mae[k].append(v)
            key = (res.get("model") or {}).get("key")
            selected[key] = selected.get(key, 0) + 1
        diff = [a - b for a, b in zip(mae["tsb"], mae["croston_sba"], strict=True)]
        n = len(diff)
        out.append({
            "profile": kind, "series": n, "mae_croston_sba": round(sum(mae["croston_sba"]) / n, 3), "mae_tsb": round(sum(mae["tsb"]) / n, 3),
            "mae_difference_tsb_minus_sba": round(sum(diff) / n, 3),
            "standard_error": round((sum((x - sum(diff) / n) ** 2 for x in diff) / (n - 1)) ** 0.5 / n**0.5, 3),
            "tsb_better_in": sum(x < 0 for x in diff), "selected": selected,
        })  # fmt: skip
    return out


def obs(vals: list[float]) -> list[RawObs]:
    return [
        RawObs(i, "DEMAND", D0 + timedelta(days=i), D0 + timedelta(days=i + 1), v, "EA", f"h{i}")
        for i, v in enumerate(vals)
    ]


def main() -> None:
    rows = []
    lim = ForecastLimits()
    for n in (60, 180, 365, 730):
        for kind in ("stable", "trend", "seasonal", "intermittent"):
            vals = make(kind, n, seed=n)
            cfg = ForecastConfig(horizon=14, n_folds=6, lookback_periods=min(730, n))
            t = time.perf_counter()
            res = run_pipeline(obs(vals), cfg, lim)
            total = time.perf_counter() - t
            row = {"kind": kind, "periods": n, "status": res["status"], "total_s": round(total, 3)}
            if "timings" in res:
                row |= {
                    "prepare_s": res["timings"].get("prepare"),
                    "backtest_s": res["timings"].get("backtest"),
                    "final_fit_s": res["timings"].get("final_fit"),
                }
            if res.get("model"):
                sel = res["model"]["key"]
                ev = res["evaluation"]
                row |= {"selected": sel, "selection_status": res["selection"]["status"], "mase": ev[sel]["overall"]["mase"]["value"], "naive_mase": ev.get("naive", {}).get("overall", {}).get("mase", {}).get("value"), "folds": len(res["validation"]["fold_train_lengths"])}  # fmt: skip
            rows.append(row)
    # single-fit cost per model on 365 periods
    y = make("seasonal", 365, 1)
    d = [D0 + timedelta(days=i) for i in range(365)]
    fit = {}
    for k in (
        "naive",
        "seasonal_naive",
        "moving_average",
        "ses",
        "holt_damped",
        "holt_winters",
        "arima_like",
        "lag_ridge",
    ):
        t = time.perf_counter()
        run_model(k, y, 14, 7, d, "daily")
        fit[k] = round(time.perf_counter() - t, 4)
    _ = bt
    out = {
        "note": "synthetic series only; timings are wall-clock on this machine",
        "pipeline": rows,
        "single_fit_seconds_365_periods": fit,
        "intermittent_croston_vs_tsb": intermittent_comparison(),
    }
    if "--json" in sys.argv:
        print(json.dumps(out, indent=2))
        return
    for r in rows:
        print(r)
    print("single fit (s), 365 periods:", fit)
    for r in out["intermittent_croston_vs_tsb"]:
        print(r)


if __name__ == "__main__":
    main()
