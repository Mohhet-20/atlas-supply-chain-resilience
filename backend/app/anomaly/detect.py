"""Causal robust anomaly scoring for one ordered series (methodology ``anom-1``). Pure and deterministic.

Each value is compared with the ``window`` values *before* it (never itself, never later values), so a score is exactly
what could have been computed when the value arrived, and one extreme value cannot hide itself by inflating its own
baseline.

Score: the modified z-score of Iglewicz & Hoaglin (1993), ``0.6745 * (x - median) / MAD``, flagged when ``|z| >=
threshold`` (3.5 is their recommendation). Median and MAD are used instead of mean and standard deviation because a
handful of earlier outliers barely moves them. When the MAD is zero (more than half of the window is one value) the
scale falls back to ``1.2533 * mean absolute deviation from the median`` (the normal-consistent constant, so the two
scales agree on normal data); when that is zero too the window is constant and any different value is flagged with no
finite score.

Intermittent series (more than half of the window is zero) are scored on their *non-zero sizes* only, the same
decomposition Croston's method uses: a zero is never an anomaly there, and a non-zero value is compared with earlier
non-zero values. Without this, every ordinary order in a sparse series would look extreme against a median of zero.

An anomaly is an unusual observation relative to the series' own recent history. It is not a disruption, an error or a
cause, and it says nothing about why the value is unusual.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

METHOD_VERSION = "anom-1"
MAD_TO_SIGMA = 0.6745  # Phi^-1(0.75): makes MAD comparable to a standard deviation on normal data
MEANAD_TO_SIGMA = 1.2533  # sqrt(pi / 2)


@dataclass(frozen=True)
class Params:
    window: int = 30
    min_history: int = 8
    threshold: float = 3.5

    def __post_init__(self) -> None:
        if not 3 <= self.min_history <= self.window <= 365:
            raise ValueError("Need 3 <= min_history <= window <= 365.")
        if not 1.0 <= self.threshold <= 20.0:
            raise ValueError("threshold must be between 1 and 20.")


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


@dataclass
class Score:
    index: int
    value: float
    status: str  # SCORED | INSUFFICIENT_HISTORY | ZERO_IN_INTERMITTENT
    baseline: float | None = None
    scale: float | None = None
    scale_method: str | None = None  # MAD | MEAN_ABS_DEV | CONSTANT
    z: float | None = None
    anomalous: bool = False
    direction: str | None = None  # HIGH | LOW
    history_size: int = 0
    intermittent: bool = False

    def as_dict(self) -> dict[str, Any]:
        def r(x: float | None) -> float | None:
            return None if x is None else round(x, 4)

        return {
            "index": self.index, "value": self.value, "status": self.status, "baseline_median": r(self.baseline),
            "scale": r(self.scale), "scale_method": self.scale_method, "z": r(self.z), "anomalous": self.anomalous,
            "direction": self.direction, "history_size": self.history_size, "intermittent": self.intermittent,
        }  # fmt: skip


def score_series(values: list[float], params: Params = Params()) -> list[Score]:  # noqa: B008 - frozen, immutable
    out: list[Score] = []
    for i, x in enumerate(values):
        window = values[max(0, i - params.window) : i]
        intermittent = len(window) > 0 and sum(1 for v in window if v == 0) * 2 > len(window)
        history = [v for v in window if v != 0] if intermittent else window
        if intermittent and x == 0:
            out.append(Score(i, x, "ZERO_IN_INTERMITTENT", history_size=len(history), intermittent=True))
            continue
        if len(history) < params.min_history:
            out.append(Score(i, x, "INSUFFICIENT_HISTORY", history_size=len(history), intermittent=intermittent))
            continue
        med = _median(history)
        mad = _median([abs(v - med) for v in history])
        sc = Score(i, x, "SCORED", baseline=med, history_size=len(history), intermittent=intermittent)
        if mad > 0:
            sc.scale, sc.scale_method = mad / MAD_TO_SIGMA, "MAD"
        else:
            mean_ad = sum(abs(v - med) for v in history) / len(history)
            if mean_ad > 0:
                sc.scale, sc.scale_method = mean_ad * MEANAD_TO_SIGMA, "MEAN_ABS_DEV"
            else:
                sc.scale_method = "CONSTANT"
        if sc.scale:
            sc.z = (x - med) / sc.scale
            sc.anomalous = abs(sc.z) >= params.threshold
        else:
            sc.anomalous = x != med
        if sc.anomalous:
            sc.direction = "HIGH" if x > med else "LOW"
        out.append(sc)
    return out
