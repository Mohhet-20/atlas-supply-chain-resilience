# Demand forecasting: preparation, candidates, backtests and selection

Algorithm version `fc-2` (models version `1`). Code: `app/forecast/`. One run forecasts one product at one facility.

A forecast is a statistical estimate of future demand, conditional on the history it was trained on. It is not an
observation, a commitment or a guarantee. When the history is too short, too sparse, too stale or too noisy, the run
declines to forecast instead of guessing.

## Pipeline

| Step | Module | What happens |
|---|---|---|
| Prepare | `prep.py` | Resolve the demand basis (AUTO, CONSUMPTION, DEMAND or SALES; ADJUSTMENT rows are never demand), cut the lookback window, validate units, drop duplicates, aggregate to daily or weekly periods. |
| Missing vs zero | `prep.py` | An absent period is **missing**, not zero, unless the source contract says so (`missing_means_zero`). Missing periods are imputed (`interpolate_linear` by default, or `carry_forward`) within `max_gap_periods`, or the run is rejected. Every imputation is listed in the result. |
| Outliers | `prep.py` | Detected with a robust rule (MAD by default, or IQR) on deviations from the median of the same seasonal position. The default only flags them; `transform` caps them and `exclude` removes them from training, by configuration. |
| Diagnose | `diagnostics.py` | Pattern labels with their evidence: insufficient history, poor data quality, sparse, intermittent (with the Syntetos-Boylan class from ADI and CV²), trending, seasonal, volatile. |
| Plan folds | `backtest.py` | Rolling-origin (expanding-window) folds; see below. |
| Backtest | `backtest.py` | Every eligible candidate is fitted on each fold's training periods and scored on the periods that follow. |
| Select | `backtest.py` | Deterministic rule; see below. |
| Intervals | `intervals.py` | Empirical, from the backtest residuals; reported only where the evidence supports them. |
| Final fit | `pipeline.py` | The selected model is refitted on the whole prepared history and forecasts `horizon` periods from the origin. |

The run is stale (`stale_data`) when the latest observation is more than `max_stale_periods` periods before the origin.

## Candidates

| Key | Family | Method | Eligible when |
|---|---|---|---|
| `naive` | baseline | Last value | always (1 period) |
| `seasonal_naive` | baseline | Value one season earlier | a seasonal period is set and one full season exists |
| `historical_mean` | baseline | Mean of the history | 3 periods |
| `moving_average` | smoothing | Mean of the last season (or 4 periods) | 3 periods |
| `ses` | smoothing | Simple exponential smoothing, alpha by grid search | 8 periods |
| `holt_damped` | smoothing | Holt's linear method with a damped trend, grid search | 12 periods |
| `holt_winters` | smoothing | Additive Holt-Winters, grid search | two full seasons |
| `arima_like` | statistical | AR(p) on the series or its first difference (p ≤ 3, d ≤ 1, no MA terms), least squares, chosen by AICc | 20 periods |
| `croston_sba` | intermittent | Croston with the Syntetos-Boylan correction: forecast = (1 − α/2)·z/p | intermittent, 10 periods |
| `tsb` | intermittent | Teunter-Syntetos-Babai: forecast = p·z, where p is the probability of demand | intermittent, 10 periods |
| `lag_ridge` | ml | Ridge regression on lags and calendar features, forecast recursively | max(40, 4 × season) periods |

"Intermittent" for the two intermittent models means at least 25% of periods are zero and at least 3 are non-zero.
Pattern diagnosis labels a series intermittent from 30%, so a series with 25–30% zeros gets both candidates without
carrying the label.

### Intermittent demand: Croston/SBA and TSB

Both separate *whether* demand occurs from *how much* occurs, instead of treating the zeros as Gaussian noise around a
small mean. They differ in what happens when no demand occurs:

- **Croston/SBA** updates the demand size z and the interval p between demands **only in periods with demand**. Through a
  run of zeros nothing changes, so an item that has stopped selling keeps its last positive forecast indefinitely.
- **TSB** (Teunter, Syntetos and Babai, 2011) smooths the probability of demand **every period**:
  p ← p + β(1[y > 0] − p), and the size z ← z + α(y − z) only when y > 0. Through k zero periods p falls by a factor of
  (1 − β)^k, so the forecast of a dying item decays towards zero.

TSB starts at the first non-zero period with z equal to that demand and p = 1 / (its position). α ∈ {0.1, 0.2, 0.3} and
β ∈ {0.02, 0.05, 0.1, 0.2} are chosen by one-step in-sample **squared** error. Absolute error is not used for this
choice: on a mostly-zero series it is minimised by forecasting zero, so it would favour the fastest decay. (Croston/SBA
chooses its α by one-step absolute error, as before.)

Measured on synthetic intermittent profiles, out of sample, TSB matches SBA on stationary demand and is much more
accurate once demand stops; the numbers are in [`../models.md`](../models.md). Neither is forced: the backtest decides.

## Rolling-origin backtest

- Minimum training length: `min_train_periods`, or by default the largest of the history minimum (14), two seasons and
  half the history.
- Evaluation horizon: the configured horizon, shortened if the history cannot support it (the result says so).
- Up to `n_folds` origins (default 6), `fold_step` periods apart, ending at the last period that leaves a full
  evaluation window. Fewer than 3 folds: no selection (`insufficient_evidence`).
- Each fold trains on `y[:origin]` only. Lag features are shifted, so they use only history. Imputed or excluded actuals
  are never scored. Selection uses backtest folds only, never the forecast period.

## Metrics

Errors are forecast − actual, so a positive bias means over-forecasting. An undefined metric is reported as `null` with
a note, never as a number.

| Metric | Formula | Undefined when |
|---|---|---|
| MAE | mean(\|f − a\|) | no scored pairs |
| RMSE | sqrt(mean((f − a)²)) | no scored pairs |
| WAPE | Σ\|f − a\| / Σ\|a\| | the actuals sum to zero |
| MASE | MAE ÷ the one-step naive MAE on the fold's training window, averaged over folds | a fold's naive scale is zero |
| Bias | mean(f − a) | no scored pairs |
| sMAPE | mean(2\|f − a\| / (\|a\| + \|f\|)), 0–2 | every pair is a = f = 0 (those pairs are excluded and counted) |

Each metric is reported overall, per fold and per horizon.

## Selection

1. Only candidates scored on every fold compete.
2. Rank by `selection_metric` (default MASE; if it is undefined for any candidate, MAE is used and the result says so).
3. Among models within 1% of the best score, the simplest (lowest complexity rank, then key) is chosen.
4. A non-baseline model must beat the best baseline (naive, seasonal naive or mean) by at least `min_improvement`
   (default 5%) **and** in a majority of folds. Otherwise the baseline is kept and the status is `no_reliable_winner`.

The result records the ranking, the rationale in words, skipped candidates and why.

## Prediction intervals

Intervals come from the backtest residuals (actual − forecast), as split-conformal-style empirical quantiles. For level
L, the lower and upper offsets are the order statistics floor((n+1)(1−L)/2) and ceil((n+1)(1+L)/2) of the residuals.
Horizons are grouped into bands so that each band has enough residuals (at least `min_interval_calibration_n`, and at
least 2/(1−L) − 1 so the ranks exist). If a band cannot be supported, **no interval is produced**. With `nonnegative`
(the default), forecasts and bounds are clipped at zero and the clipping is counted in the result.

Coverage is checked out of sample: each fold is scored with offsets calibrated only on earlier folds, and the empirical
coverage and mean width are reported. With few folds this is an estimate from a handful of points, not a guarantee, and
it assumes future errors resemble backtest errors.

## Reproducibility

The run stores the configuration and its hash, the algorithm and model versions, the feature version and a hash of the
prepared data. Every model is deterministic (no random search), so the same configuration on the same stored demand
reproduces the same forecast.

## Performance

`scripts/forecast_benchmark.py` times the whole pipeline on synthetic series of 60–730 daily periods and single fits of
each model, and compares Croston/SBA with TSB on intermittent profiles.

## Limitations

- **Synthetic evidence only.** No accuracy figure in this repository comes from real demand.
- **One series at a time.** No hierarchy, no pooling across products or facilities, and no cross-learning.
- **No external drivers.** Promotions, prices, weather and events are not modelled; `lag_ridge` uses only lags and the
  calendar.
- **Point forecasts plus empirical intervals.** There is no full predictive distribution, so the stockout simulation
  resamples recorded demand rather than forecast errors.
- **Short histories decline.** Fewer than 14 periods, or too few folds, gives no forecast or no selection rather than
  a guess.
