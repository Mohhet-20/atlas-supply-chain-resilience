# Anomaly detection: unusual lead times and demand

Methodology version `anom-1`. Endpoints: `GET /api/v1/anomalies/lead-time` and `GET /api/v1/anomalies/demand`.
Screen: **Risk & analysis → Anomalies**.

An anomaly is a value that is unusual against the **same series' own earlier values**. It is a prompt to look, not a
disruption, a data error or a cause. Nothing is written: results are computed on request from stored observations.

## Architecture

| Layer | Module | Responsibility |
|---|---|---|
| Scorer | `app/anomaly/detect.py` | Pure, causal robust scoring of one ordered series. No database. |
| Service | `app/anomaly/service.py` | Loads deliveries and demand periods, builds the series, scores them, names entities. |
| API | `app/api/v1/anomalies.py` | Viewer role, organisation-scoped, bounded scope (the lead-time record limit; 50,000 demand periods). |
| UI | `frontend/src/pages/AnomaliesPage.tsx` | Summary, ranked tables, limitations. |

## Series

- **Lead time:** completed deliveries, measured as order-to-receipt in calendar days with the existing lead-time
  semantics (`app/leadtime`). Cancelled, partial, censored and chronologically invalid orders are excluded and
  counted, exactly as in Delivery intelligence. One series per supplier (`group_by=supplier`, the default) or per
  supplier and destination (`group_by=lane`), ordered by completion time.
- **Demand:** one series per product, facility and demand kind (CONSUMPTION, DEMAND, SALES), ordered by period
  start. ADJUSTMENT rows are corrections, not demand, so they are excluded.

## The score

For each value, the baseline is the `window` values **before** it (default 30). Scoring never uses the value itself
or any later value, so:
- the score is exactly what could have been computed when the value arrived;
- an extreme value cannot inflate its own baseline and hide;
- adding later data never changes an earlier score (a test checks this).

The score is the **modified z-score** of Iglewicz and Hoaglin (1993):

    z = 0.6745 · (x − median) / MAD

A value is flagged when |z| ≥ `threshold` (default 3.5, their recommendation). With fewer than `min_history` earlier
values (default 8), a value is `INSUFFICIENT_HISTORY` and not scored.

**Why median and MAD rather than mean and standard deviation?** One earlier outlier inflates a standard deviation and
masks the next one. The median and MAD tolerate up to half the window being contaminated. 0.6745 = Φ⁻¹(0.75) makes
the MAD comparable to a standard deviation on normal data. On 5,000 i.i.d. normal values the flag rate is under 1%,
which a test asserts; the theoretical rate is about 0.05%.

**Degenerate scale.** When the MAD is zero (more than half the window is one value), the scale falls back to
1.2533 × the mean absolute deviation from the median. √(π/2) is the normal-consistent constant, so the two scales
agree on normal data. When that is zero too, the window is constant: any different value is flagged with no finite
score (`scale_method = CONSTANT`).

**Intermittent demand.** When more than half of the window is zero, the series is treated as intermittent and scored on
its non-zero sizes only, the same decomposition Croston's method uses. A zero is never an anomaly there, and a non-zero
value is compared with earlier non-zero values. Without this, every ordinary order in a sparse series would look
extreme against a median of zero.

## Choice of method

| Option | Why not (here) |
|---|---|
| Mean ± k·SD | Not robust; masking by earlier outliers |
| Isolation Forest / LOF | Multivariate methods for feature vectors. Each series here is one-dimensional, they would add a dependency and randomness, and their scores have no unit a planner can read |
| Forecast residuals | Would tie anomaly flags to whichever forecast model was selected, and to its own errors. A possible extension for seasonal series |
| STL decomposition + robust z | Handles seasonality but needs two or more full seasons per series, which most series here do not have |

The robust z-score is the simplest method that is robust, causal, explainable in one sentence and testable against
hand-computed values.

## Parameters

`window` (3-365), `min_history` (3-`window`), `threshold` (1-20), `limit`, and filters (`supplier_id`,
`product_id`, `facility_id`, `as_of` for lead time). Invalid combinations return 422.

## Measured performance

Both reports are computed on request from stored rows. [`scripts/report_benchmark.py`](../../scripts/report_benchmark.py)
times them end to end through the API on synthetic data (deliveries through the real import path); the result is in
`scripts/report_benchmark_result.json`. One run of seven warm requests per size, so differences of a few tens of percent
between runs are noise.

| Report | Scope | Cold request | Warm median | Peak Python memory |
|---|---|---:|---:|---:|
| Demand | 50 series × 52 weeks (2,600 periods) | 0.29 s | 0.03 s | 1 MB |
| Demand | 200 × 104 (20,800 periods) | 0.56 s | 0.33 s | 12 MB |
| Demand | 480 × 104 (49,920 periods; the cap is 50,000) | 1.16 s | 0.70 s | 29 MB |
| Lead time | 2,000 deliveries | 0.09 s | 0.09 s | 4 MB |
| Lead time | 8,000 deliveries | 0.47 s | 0.45 s | 14 MB |
| Lead time | 19,000 deliveries (the cap is 20,000) | 0.98 s | 1.03 s | 33 MB |

Profiling the largest demand report showed that over half the time went into building ORM objects for rows of which
only seven columns are used. Both reports now read column rows instead (the tenant filter still applies, and a test
checks that each organisation sees only its own series). That cut the largest demand report from 1.21 s to 0.70 s and
its memory from 99 MB to 29 MB, and halved the memory of the largest lead-time report (60 MB to 33 MB). Lead-time time
did not change measurably: most of it is resolving each order line's snapshots and events.

The reports are not cached. The lead-time report is evaluated as of the request time by default, so successive requests
would rarely share a key, every demand or delivery import would have to invalidate the cache, and about one second at the
row caps does not justify that.

## Limitations

- No seasonality adjustment: a regular seasonal peak can be flagged when the window does not contain the last one.
- After a lasting level shift (a new lane, a new contract), the first values after the shift are flagged. The
  detector then adapts as the window fills.
- Lead time uses one fixed definition (order-to-receipt, calendar days). Other definitions remain available in
  Delivery intelligence.
- Flags are not stored or tracked over time. The alerting detector `recent_anomaly` turns recent flags into alerts
  (see below), and the alert itself is what is tracked.

## Alerts

An alert rule using the `recent_anomaly` detector re-scores the chosen series on each evaluation, with the rule's own
`window`, `min_history` and `threshold`. It raises an alert for each flagged value whose demand period ended, or whose
delivery completed, within `recent_days`, optionally only `HIGH` or `LOW` ones.

| Property | Value |
|---|---|
| Basis | `observed`: the value is recorded; the "unusual" judgement is the detector's. |
| Subject | Demand: product and facility. Lead time: supplier. |
| De-duplication | By the anomalous period or order reference, so the same value raises one alert. |
| Auto-resolve | Not applied: a recorded value does not stop having been unusual. |
