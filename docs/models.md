# Model inventory - what is machine learning, what is a rule, what is optimisation

Summarised from the code. No accuracy figure is quoted
because none was measured on real data: evaluation in this repository uses synthetic fixtures that verify
the software, not predictive performance.

| Capability | Kind | Algorithm (as implemented) | Evaluation in repo | Key limitation |
|---|---|---|---|---|
| Supplier risk `rm-1` | **Rule-based score** (human-configured weights/thresholds) | Weighted category factors, evidence coverage, reliability band | Hand-computed unit tests | Not a probability, not trained, not validated against outcomes |
| Demand forecasting `fc-2` | **Statistical time-series** | naive, seasonal naive, mean, moving average, SES, damped Holt, Holt-Winters, ARIMA-like (OLS); for intermittent series Croston (SBA) and TSB, whose demand probability decays through runs of zeros | Rolling-origin backtests, MAE/MASE-style metrics, leakage tests, prediction intervals; TSB against SBA on synthetic intermittent profiles (below) | Pure Python; short synthetic series only; no external regressors |
| Lead-time estimates | Statistical + **ridge regression** | Global/supplier/lane/hierarchical medians; ridge on delivery features | Time-split validation in tests | Needs enough recorded deliveries; otherwise reports insufficient data |
| Late-delivery risk | **Base-rate, supplier-rate, logistic regression** | Pure-Python logistic fit | Calibration/discrimination metrics computed by model-ops on fixtures | Probabilities are calibrated only if held-out evidence says so; otherwise a score |
| Explainability | Model-intrinsic | Coefficients, permutation importance (fixed seed); transparent weights | Tests assert unsupported methods return `unsupported` | SHAP, LIME, counterfactual, causal are **not implemented** |
| Route optimization | **Optimisation** (graph algorithms) | Shortest/constrained paths on a transport network | Compared with exhaustive enumeration on random small graphs | Costs/transit times are user-registered data |
| Supplier substitution | **Optimisation** (exact) | Branch-and-bound / dynamic programming, statuses OPTIMAL / INFEASIBLE / BOUND_EXCEEDED | Compared with exhaustive enumeration on random problems | Bounded search; reports BOUND_EXCEEDED rather than guessing |
| Inventory optimisation | **Simulation + policy search** | Safety stock formulas, (s,Q)/(s,S) policies, seeded Monte-Carlo | Math tests, engine tests | "Best" means lowest simulated cost among listed candidates, not a global optimum |
| Resilience optimisation | **Multi-objective candidate evaluation** | Six objectives, constraint filtering, Pareto set, sensitivity | Engine and API tests | Candidate set is enumerated/bounded, not a continuous solver |
| Disruption simulation | **Simulation** (deterministic) | Rule-driven propagation over graph with documented assumptions | Engine tests | Results are scenario outcomes, not forecasts |
| Cascading impact | **Structural analysis** | Tiered exposure, criticality, alternatives | Engine tests | Potential exposure, not predicted loss |
| Network vulnerability `vul-1` | **Graph algorithms + transparent weighted score** | Dominator tree (single points of failure), alternative origins, reach, Brandes betweenness | Dominators and betweenness checked against brute force on random graphs | Structural only: no capacity, volume or shares; scores are rankings, not probabilities |
| Probabilistic stockout `stk-mc-1` | **Simulation** (seeded Monte Carlo, empirical resampling) | Circular block bootstrap of recorded daily demand; per-supplier empirical receipt delays with pooled and no-delay fallbacks; censored stockout-day percentiles; one-at-a-time sensitivity | Path equal to the deterministic projection on 300 random cases; Binomial and two-point analytic checks; leakage tests; rolling-origin backtest (Brier score, reliability) | Not calibrated on real data; demand and delays assumed to vary as in the history window, independently |
| Anomaly detection `anom-1` | **Robust statistics** | Causal modified z-score (median/MAD) per series; intermittent series scored on non-zero sizes | Hand-computed values, causality test, false-positive rate on normal noise | No seasonality adjustment; an anomaly is not a disruption |
| Thresholds | **Human-configured** | Alert rules, stockout thresholds, service targets | Config validation tests | Defaults are examples, not industry benchmarks |

Intermittent demand, Croston (SBA) against TSB: out-of-sample MAE from the platform's own rolling-origin backtest on 30
synthetic 180-day series per profile (`scripts/forecast_benchmark.py`, `intermittent_croston_vs_tsb`):

| Profile | SBA | TSB | TSB − SBA (± standard error) | TSB better in |
|---|---:|---:|---:|---:|
| Stationary (30% of days, sizes 3/5/8) | 2.241 | 2.262 | +0.021 ± 0.013 | 9 of 30 |
| Obsolescence (no demand in the last 30% of days) | 1.559 | 0.109 | −1.450 ± 0.084 | 30 of 30 |
| Fading (probability falls from 0.40 to 0.05) | 1.084 | 0.979 | −0.106 ± 0.067 | 15 of 30 |

TSB is no better on stationary demand and much better once demand has stopped, because Croston and SBA update only
when demand occurs and keep forecasting the last positive rate. On the obsolescence profile the naive forecast (zero)
was still selected every time; on the fading profile the difference is under two standard errors. Selection between
the models stays with the rolling-origin backtest; TSB is one more candidate, not a default. Synthetic profiles only.

Not present: deep learning, gradient boosting, clustering, NLP, computer vision, SHAP/LIME, any
externally trained or downloaded model, any model-serving infrastructure.

Reproducibility: forecasting, replenishment simulation, stockout simulation and permutation importance take explicit seeds and the
tests assert repeatable output; model runs store version, configuration and input fingerprints. Cross-platform
bitwise reproducibility was not tested.

Leakage and validation: rolling-origin splits and a leakage check for engineered features exist for
forecasting; lead-time models use time-ordered splits. They have been exercised only on synthetic data.
