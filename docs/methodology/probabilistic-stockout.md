# Probabilistic stockout simulation

Method version `stk-mc-1`. It is an optional part of a stockout analysis (`inv-1`), and stores one result per finding
in `stockout_findings.simulation`.

Screens:
- **Inventory → Analyses**: turn on "Add a probabilistic simulation" when starting an analysis.
- **Inventory → Analyses → (analysis) → Details**: the simulation panel.

The deterministic projection answers one question: when does stock run out if demand and deliveries behave exactly as
assumed? The simulation asks a different one: if demand and receipt timing vary the way they have varied before for
this item and this supplier, how likely is a stockout within the horizon, and when?

It resamples the item's own recorded history. It invents no observations. When the history is too short, it says so
and does not run.

The deterministic projection, classification, confidence and scenario results are never changed by the simulation.
For analyses that do not request it:
- every result is unchanged, and so is the configuration hash;
- the API adds only empty `simulation_summary` and `simulation` fields.

## Architecture

| Layer | Module | Responsibility |
|---|---|---|
| Engine | `app/inventory/montecarlo.py` | Pure functions: daily history, block bootstrap, delay pools, one path, simulation, censored percentiles, recommendations, backtest. No database, no clock. |
| Integration | `app/inventory/analysis.py` (`history_demand`, `delivery_delays`, `_simulation`) | Loads demand periods that ended before the analysis date and the completed deliveries known at the analysis time, then runs the engine beside the deterministic projection. |
| Settings | `app/inventory/config.py` (`SimulationConfig`) | Bounded, validated settings; unknown fields rejected. |
| Storage | migration `0024`: nullable JSON column `stockout_findings.simulation` | Insert-only like the rest of the finding. |
| API | `POST /inventory/analyses` (`config.simulation`), the finding endpoints, `GET /inventory/demand/stockout-backtest` | Organisation-scoped through the existing tenancy filter. |
| UI | `frontend/src/components/inventory/SimulationPanel.tsx` | Probabilities, band chart, timing distribution, sensitivity, suggestions, limits, backtest. |

It runs inside the existing analysis run: background execution, idempotency key, cancellation, heartbeat and time
budget all apply unchanged.
- **Cancellation.** A pair being simulated checks for cancellation at most once a second; a cancellation stops the
  whole run rather than being recorded as a failed pair.
- **Infrastructure.** No queue, cache or new service was added.

## Settings

| Setting | Default | Bounds | Meaning |
|---|---|---|---|
| `iterations` | 1000 | 100–5000 | Simulated paths. `iterations × horizon_days` must not exceed 1,000,000. |
| `seed` | 1 | ≥ 0 | Same seed and same inputs give the same result. |
| `history_days` | 90 | 28–730 | Demand history resampled. |
| `min_history_days` | 28 | 14–365 | Covered days needed before demand is simulated. |
| `block_days` | 7 | 1–28 | Length of the resampled blocks of consecutive days. |
| `recency_half_life_days` | off | 7–365 | Weight recent demand blocks more (below). Off means every block start is equally likely. |
| `demand_uncertainty` | on | | Vary demand. Off means demand follows the deterministic projection. |
| `delivery_uncertainty` | on | | Vary receipt timing. Off means every receipt arrives on its expected date. |
| `delivery_history_days` | 365 | 30–1095 | Completed deliveries considered. |
| `min_delivery_observations` | 8 | 3–200 | Deliveries a supplier needs before its own delays are used. |
| `probability_windows` | 7, 14, 30 | 1–365 | Windows reported, plus the horizon. Windows longer than the horizon are dropped. |
| `percentiles` | 0.1, 0.25, 0.5, 0.75, 0.9 | (0, 1) | Stockout-day percentiles. The median is always included. |
| `min_stockout_events` | 20 | 5–1000 | Simulated stockouts needed before any timing percentile is reported. |
| `alert_probability` | 0.2 | (0, 1) | Probability at which the rule-based suggestions start. |

The defaults are stated choices, not values tuned on data.

## Demand sampling

1. **Which observations.** The same demand kind as the deterministic rate is used, chosen by priority: CONSUMPTION,
   then DEMAND, then SALES. Only periods lying **wholly inside** `[as_of − history_days, as_of)` count. A period
   that ends after the analysis date is never used, so nothing recorded later can enter. Unit mismatches, negative
   quantities and other kinds are excluded and counted. Overlapping periods stop the simulation, because quantities
   would be double-counted.
2. **Daily values.** Each period's quantity is spread evenly over its days. Variation inside a multi-day period
   cannot be observed, so it is not represented, and the result says so. Days with no record are left out; they
   are never read as zero.
3. **Circular block bootstrap.** The future demand of each path is built from blocks of `block_days` consecutive
   recorded days, each starting at a uniformly chosen position, wrapping around the end. This has three effects:
   - Every sampled value is a recorded value, so demand is never negative.
   - Runs of zero days survive, so intermittent demand keeps its zero share. A test checks that an 80% zero history
     stays at 80% within ±2%.
   - Short-range autocorrelation (for example, weekly patterns within a block) is kept.
4. **Recency weighting (optional).** With `recency_half_life_days` set, block starts are no longer uniform. Each
   start is weighted 0.5^(age of the block's newest day / half-life), so a block a half-life older carries half the
   weight, and blocks do not wrap around the end. The result reports the *effective number of starting points*,
   (Σw)²/Σw², which says how much of the history still carries weight.
5. **Adjustments** are not resampled. The deterministic rate nets them in, so the two demand levels can differ, and
   the finding shows both means.

When the projection is driven by a forecast run, the simulation still resamples recorded history and says so: the
two then describe different demand assumptions.

### Why recency weighting is optional, not the default

On the synthetic series below, the backtest (rolling origin, 26 origins, 14-day horizon, 5 opening levels, 300 paths;
3 data seeds each) gave these Brier scores (lower is better):

| Synthetic demand | Equal weights | Half-life 14 | Half-life 28 | Half-life 56 |
|---|---|---|---|---|
| Rising linearly (5 → 15 a day over 300 days) | 0.26–0.31 | 0.08–0.10 | 0.10–0.14 | 0.15–0.21 |
| Step change (6 → 14 a day at day 200) | 0.24 | 0.07–0.08 | 0.09–0.11 | 0.14–0.16 |
| Flat (10 a day) | 0.046–0.053 | 0.049–0.066 | 0.046–0.053 | 0.043–0.049 |

Weighting helps a lot when the level of demand shifts, and makes little difference, sometimes slightly worse, when it
does not: with less history carrying weight, the spread is estimated from fewer days.

Because these series are synthetic, the default stays unweighted, which also leaves existing results unchanged. The
simulation panel's backtest runs both settings on the item's own history, so the choice can be made per item on its
own evidence. A test pins the step-change result.

## Receipt-timing sampling

- **Which receipts.** Exactly those the deterministic projection counts: eligible status, matching unit, and an
  expected date after the analysis date and within the horizon. A receipt excluded there (overdue, beyond the
  horizon, ineligible) is excluded here too, even if an early arrival could bring it inside the horizon.
- **Delay.** Each receipt is shifted by a delay drawn from completed deliveries known at the analysis time. The
  delay is the actual arrival minus the latest promise known then, in days, using the existing lead-time semantics
  (`app/leadtime`). Delays are rounded to whole days, with halves rounded away from zero.
- **Fallbacks**, recorded per receipt:

  | Source | When |
  |---|---|
  | The receipt's own supplier | it has at least `min_delivery_observations` completed deliveries |
  | Pooled, all suppliers | the supplier has too few, but the pool has enough |
  | No delay | the pool has too few too; the receipt arrives on its expected date |

- **Limits on arrival.** A receipt never arrives before day 1, because it is not yet in stock at the analysis time.
  A receipt pushed past the horizon is not counted.
- **Leakage guard.** Only deliveries whose arrival is at or before the analysis time and within
  `delivery_history_days` count. A test runs an analysis dated before every recorded delivery and checks that none
  is used.

## One path

Each path applies exactly the deterministic rules of `calc.project_series`:

- receipts arrive at the start of the day, before that day's demand;
- closing stock is floored at zero, and demand that cannot be covered is counted as unmet;
- a stockout is the first day closing stock reaches zero (day 0 if it is zero already);
- the safety-stock crossing is the first day closing stock is at or below the safety stock.

A property test compares the simulation's path function with `calc.project_series` on 300 random inputs. Opening,
demand, receipts and safety stock are all randomised, including zero and negative opening stock and receipts beyond
the horizon. The stockout day, crossing day, unmet demand, minimum and the whole series must be identical.

## Random numbers

Each path `r` uses two independent generators, one for demand and one for delays. Each is seeded from a string
(`stk:{seed}:{r}:demand`, `stk:{seed}:{r}:delay`) that Python hashes with SHA-512. Two things follow:
- the streams are stable across runs;
- path `r` draws the same demand and the same delays in every variant (common random numbers).

Cross-platform bitwise reproducibility was not tested.

## Results

| Result | Definition |
|---|---|
| P(stockout within w days) | Share of paths whose stockout day is ≤ w, for each window and the horizon. Each comes with its count and binomial Monte Carlo standard error √(p(1−p)/n). That error measures simulation noise only, not model error. |
| P(no stockout) | 1 − P(stockout within the horizon). |
| Stockout-day percentiles | Censored at the horizon (below). |
| Stockout-day distribution | Count of paths by first stockout day. Paths without a stockout are reported as a count, not drawn. |
| Inventory band | For each day, the 10th, 50th and 90th percentile and the mean of closing stock across paths (type-7 quantiles). |
| Ending and minimum inventory | Mean and the 10th, 50th and 90th percentiles across paths. |
| Expected shortage | Mean unmet demand per path. Like the deterministic figure, this is not a forecast of lost sales. |
| P(at or below safety stock) | Share of paths that reach the safety stock within the horizon. Only reported when a safety stock is configured. |
| Comparison with the deterministic result | The deterministic stockout day, and the share of simulated paths out of stock by then. |
| Risk class | HIGH ≥ 50%, ELEVATED ≥ 20%, LOW ≥ 5%, otherwise MINIMAL, on P(stockout within the horizon). These are fixed reading aids, not a validated business rule. |

### Censored percentiles

A path with no stockout within the horizon has an unknown stockout day beyond the horizon. Percentiles therefore use
the empirical inverse CDF over all paths, taking the order statistic ⌈q·n⌉, with censored paths counted as "beyond
the horizon". This leads to three rules:

- The q-th percentile is reported only when at least a share q of paths stock out within the horizon. Otherwise it
  is **beyond the horizon**.
- A percentile is always a simulated day, never an interpolation across the censoring point.
- No percentile is reported from fewer than `min_stockout_events` simulated stockouts (**insufficient events**).

## Uncertainty decomposition

When both sources are varied, the simulation also runs two one-source variants with the same draws:

- demand varied, receipts on their expected dates;
- receipt timing varied, demand as in the deterministic projection.

It reports the three horizon probabilities. The larger one-source value is named "dominant" only when it exceeds the
other by more than 5 percentage points; otherwise the two are reported as similar.

This is a **one-at-a-time sensitivity**. It shows which source moves the probability more under this model. It is not
a causal attribution, and the parts need not add up to the combined value.

## Suggestions

These are rule-based and never automatic. Each states the rule that fired and the numbers behind it.

| Rule | Fires when |
|---|---|
| `DELIVERY_TIMING_DOMINATES` | P ≥ the alert level and receipt timing is dominant. Suggests confirming the dates with the supplier and considering expediting. |
| `DEMAND_VARIABILITY_DOMINATES` | P ≥ the alert level and demand is dominant. Suggests reviewing the safety stock, and notes when it is below the existing statistical estimate. |
| `MEDIAN_STOCKOUT_WITHIN_LEAD_TIME` | The median stockout day is within the policy lead time, so an order placed today would likely arrive late. |
| `RISK_ABOVE_ALERT` | P ≥ the alert level and the previous rule did not fire. |
| `SAFETY_STOCK_LIKELY_USED` | At least 50% of paths reach the safety stock. |
| `THIN_DELIVERY_HISTORY` | Some receipts use pooled delays or no delay at all. |
| `NO_ACTION_INDICATED` | Nothing else fired and P < 5%. |

## Alerts

An alert rule using the `stockout_probability` detector reads the newest completed baseline analysis that requested a
simulation. It looks at the 20 newest baseline analyses, so a newer analysis without a simulation does not hide it.
It raises an alert for each product-facility pair whose simulated probability for the horizon, or for `within_days`,
is at or above the rule's threshold.

| Property | Value |
|---|---|
| Basis | `predicted`, the same as projected stockouts. The alert text and evidence say the probability is simulated and not calibrated. |
| Evidence | Method, count of paths, simulation error, median stockout day, deterministic stockout day and seed. |
| No data, never matched | An analysis older than `max_age_days`; a pair whose simulation did not run; a window the analysis did not compute. |
| Auto-resolve | Supported: when a newer simulation evaluates the pair below the threshold, its open alert is resolved. Pairs not evaluated keep their alert. |

## Backtest

The endpoint is `GET /inventory/demand/stockout-backtest`. It is a rolling-origin backtest of the **demand model
only**: there are no receipts, so receipt timing is not tested. Its parameters are bounded:

| Parameter | Range |
|---|---|
| horizon | 7–30 days |
| iterations | 100–500 |
| origins | up to 26 |

At each origin:

1. The simulation sees only covered days **before** the origin.
2. Opening stock is set to 0.5, 0.75, 1, 1.25 and 1.5 × the horizon's expected demand at that origin, so both
   outcomes occur.
3. The realised demand of the next horizon days is replayed from the same opening stock. Those days must all be
   covered.

An origin must be the first day of a recorded period. A period straddling the origin is known only at its end, so
its spread daily values would carry future information into the past; a test checks that weekly periods give only
week-boundary origins. A second test replaces all demand after an origin and checks that the probability issued at
that origin does not change.

| Result | Meaning |
|---|---|
| Brier score | Mean squared error of the simulated probability against the 0/1 outcome. |
| Deterministic Brier score | The same score for the 0/1 deterministic projection at the same origins, which has the same information. This is a fair reference. |
| Base rate | Share of cases that stocked out. |
| Reliability bins | Mean simulated probability against observed frequency. |
| Validation label | `SYNTHETIC` when any demand used has `SYNTHETIC_DEMO`, `SIMULATED` or `MODEL_ESTIMATE` provenance, `EMPIRICAL` otherwise, `NONE` when there was too little history. |

On synthetic data the backtest shows the method behaves as designed. It says nothing about calibration on real
operations. Cases from neighbouring origins overlap in time, so they are not independent, and with few cases the
scores are noisy.

**Calibration status.** No calibration has been measured on real data. Every probability carries a note saying it
has not been checked against outcomes unless a backtest is run.

## Performance

Measured on the development machine with `time.perf_counter`, median of 3 runs. This was one Intel laptop CPU
(Family 6 Model 170) running Python 3.11.9 with no numpy, while the full test suite ran at the same time, so the
numbers lean high. The history was 90 days with a supplier delay pool; there were one to seventeen receipts.

| Paths | Horizon | Variants | Time per pair |
|---|---|---|---|
| 1000 | 60 | 1 (one source) | 0.04 s |
| 1000 | 60 | 3 (both sources and the decomposition) | 0.11 s |
| 5000 | 60 | 3 | 0.51 s |
| 1000 | 365 | 3 | 0.39 s |
| 2739 | 365 | 3 (the cap) | 1.10 s |
| 5000 | 200 | 3 (the cap) | 1.21 s |

The analysis time budget (default 30 s) applies to the whole run. At the defaults that allows about 270 projected
pairs; at the per-pair cap, about 25. Beyond that the run stops early, marks itself incomplete and lists the missing
pairs as not analysed. The backtest at its largest settings (26 origins × 5 openings × 500 paths × 30 days) took
1.9 s.

## Limitations

- **Unexplained history.** Demand and delays are assumed to vary as they did in the history window. Trend, seasonality
  longer than a block, promotions and supply changes are not modelled.
- **Trends.** With a trend, the simulation and the deterministic projection disagree for a known reason. In the demo
  world, demand for the controller rises over 90 days. The deterministic rate (last 30 days) gives a stockout on day
  23, while the unweighted simulation (resampling all 90 days) gives a median of day 26. The finding shows both demand
  levels. With recency weighting the median moves to day 25 (half-life 28) or day 23 (half-life 14), on the demo's
  inputs, 300 paths, seed 7. No trend is extrapolated, though: future demand is never above the largest recorded
  values.
- **Independence.** Demand and receipt delays are drawn independently. Receipts of the same supplier draw their delays
  independently, so correlated delays (one late shipment holding several orders) are not represented.
- **Coarse periods.** Variation inside a multi-day period is invisible, which understates variability.
- **Short histories.** These give few distinct blocks, so the simulated spread can be too narrow.
- **Receipts.** Quantities are taken as recorded: no partial deliveries, and no receipts beyond those counted.
- **Delays.** These are measured against the latest promise known at the time; a promise revised just before arrival
  makes the delay look smaller.
- **Calibration.** Not established on real data (see Backtest).
