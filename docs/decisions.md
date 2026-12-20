# Architecture decision records

Each record states the problem, the alternatives considered, the choice, why, and what it costs. They describe the
system as it is; [architecture.md](architecture.md) has the component view.

---

## ADR-1: Modular monolith

- **Problem.** Fifteen analytical areas share one domain model (suppliers, facilities, products, relationships) and
  need transactional consistency between registry edits and the analyses that cite them.
- **Alternatives.** Microservices per area; a monolith without internal boundaries; a modular monolith.
- **Choice.** A modular monolith: one FastAPI process, one schema, one package per area (`app/<area>/`) with pure
  calculation modules separated from run orchestration and persistence.
- **Why.** One transaction can cover a registry change and its audit record. Engines are unit-testable without HTTP.
  There is no network hop or distributed failure mode between areas.
- **Trade-offs.** Vertical scaling only. A slow analysis shares the process; run limits and time budgets contain it.
- **Operations.** One image to deploy; an optional worker process for timers, webhooks and exports.

## ADR-2: SQLite by default, PostgreSQL supported

- **Problem.** The system must run with zero setup locally and in tests, and also on a shared database.
- **Alternatives.** PostgreSQL only; SQLite only; both through SQLAlchemy.
- **Choice.** Both. Migrations and the full test suite run on each; SQLite-specific tests are marked.
- **Trade-offs.** SQLite has one writer, so writes queue behind `BEGIN IMMEDIATE`. PostgreSQL triggers enforce
  append-only tables that SQLite enforces through the ORM guard and triggers of its own.

## ADR-3: Pure-Python numerical code (no NumPy, no scikit-learn)

- **Problem.** Forecasting, regression, optimisation and graph algorithms need numerical code.
- **Alternatives.** NumPy/SciPy/scikit-learn/statsmodels/NetworkX; pure Python.
- **Choice.** Pure Python.
- **Why.** The data sizes are small (series of hundreds of points, networks of thousands of nodes). Every formula is
  inspectable and tested against hand-computed or brute-force values. The dependency surface and image size stay
  small, and results are bit-for-bit reproducible across platforms.
- **Trade-offs.** It is slower on large data and lacks battle-tested implementations. The measured costs are in the
  methodology documents. Moving to NumPy becomes worthwhile when a series or network is large enough that request
  latency matters; the pure functions have stable signatures, so they can be swapped one at a time.

## ADR-4: Rule-based supplier risk, not a classifier

- **Problem.** Planners want a supplier risk ranking.
- **Alternatives.** A trained classifier (logistic regression, gradient boosting); a transparent rule-based score.
- **Choice.** A rule-based score (`rm-1`) with evidence coverage and a reliability band, explicitly labelled as an
  indicator, not a probability.
- **Why.** There are no labelled supplier-failure outcomes. A classifier trained on synthetic labels would report
  metrics that mean nothing. Where labels exist (late deliveries), ATLAS does train and evaluate models
  ([models.md](models.md)).

## ADR-5: Exact optimisation on bounded problems

- **Problem.** Sourcing, routing and resilience choices are combinatorial.
- **Alternatives.** An external MILP solver; heuristics; exact search within stated bounds.
- **Choice.** Exact search within bounds. Above the bounds the result is `BOUND_EXCEEDED`, never a heuristic answer
  presented as optimal.
- **Trade-offs.** Large instances get no answer rather than an approximate one.

## ADR-6: Analyses as persisted runs

- **Problem.** Results must be reproducible and citable as decision evidence.
- **Choice.** Long analyses are runs with inputs hash, method version, limits, status and provenance; results tables are
  insert-only.
- **Exception.** Request-time structural reports (network summary, network vulnerability, anomalies) are not runs.
  They are cheap, deterministic functions of current data and write nothing. They can be promoted to runs if they
  need to be cited or compared over time.

## ADR-7: Tenant isolation at the query layer

- **Problem.** Several organisations share one database.
- **Alternatives.** A database per tenant; PostgreSQL row-level security; filters in every query; a session-level
  filter.
- **Choice.** A session-level filter (`with_loader_criteria`) adds `organization_id` to every ORM query, plus an insert
  check and a cross-reference check ([security/TENANT_ISOLATION.md](security/TENANT_ISOLATION.md)).
- **Why.** A query cannot forget the filter. New features inherit isolation: the vulnerability and anomaly endpoints
  added no tenancy code, and their tests prove a second organisation sees nothing.
- **Trade-offs.** Raw SQL would bypass it, so the application uses none.

## ADR-8: No task queue, cache server, message broker or WebSockets

- **Problem.** Some analyses are long-running, and dashboards could update live.
- **Alternatives.** Celery/RQ with Redis; Kafka; WebSockets or Server-Sent Events.
- **Choice.** None of these. Runs execute in the API process or the optional worker with bounded concurrency, and the
  UI polls run status.
- **Why.** Measured workloads finish within seconds, and the load test shows the database writer, not the
  scheduler, is the constraint. A broker would add a stateful service to operate, secure and isolate per tenant with
  no measured benefit. Live push is worth adding when there is an event that must be seen within seconds (for example
  a critical alert); it must then be authenticated per connection and scoped per organisation.

## ADR-9: Single points of failure from the dominator tree

- **Problem.** "Which suppliers and sites does the network depend on with no alternative?"
- **Alternatives.** Degree or betweenness ranking; undirected articulation points; removing each node and re-running
  reachability (O(V·(V+E))); dominators.
- **Choice.** Dominators over a virtual root feeding all origins (Cooper-Harvey-Kennedy), plus alternative-origin
  counts, reach, and betweenness for facilities.
- **Why.** Dominance is the exact definition of "every recorded supply path to T passes through X". Centrality is
  a proxy for that. Articulation points ignore direction. Brute-force removal gives the same answer much more slowly,
  so it is used as the test oracle instead.
- **Trade-offs.** It is structural only: capacity and shares do not affect dominance
  ([methodology/network-vulnerability.md](methodology/network-vulnerability.md)).

## ADR-10: Robust, causal anomaly scoring

- **Problem.** Flag unusual lead times and demand without labelled anomalies.
- **Alternatives.** Mean ± k·SD; Isolation Forest / LOF; forecast residuals; STL plus a robust z-score.
- **Choice.** A modified z-score (median/MAD) against a trailing window, with intermittent series scored on non-zero
  sizes.
- **Why.** Robust to earlier outliers, causal (no look-ahead), explainable in one sentence, testable against
  hand-computed values. Multivariate detectors add randomness and dependencies for one-dimensional series.
- **Trade-offs.** No seasonality adjustment
  ([methodology/anomaly-detection.md](methodology/anomaly-detection.md)).

## ADR-11: Deterministic scenarios; uncertainty only where there are distributions

- **Problem.** Should disruption scenarios be Monte Carlo simulations?
- **Choice.** The scenario engine (`sim-1`) stays deterministic: a scenario is a stated hypothetical, and identical
  inputs give identical results. Seeded Monte Carlo is used where the inputs have empirical distributions, in
  replenishment policy evaluation (demand and lead-time draws, paired across policies).
- **Why.** Sampling durations or severities from invented distributions would present assumptions as uncertainty
  estimates. Comparing explicit scenarios (7 days vs 14 days, with and without an alternate) answers the same question
  honestly.
- **Applied to stockouts (`stk-mc-1`).** Stockout analysis now has an optional probabilistic simulation, because both
  of its uncertain inputs have recorded history:
  - demand is resampled by circular block bootstrap of the item's covered days;
  - receipt timing is resampled from the supplier's completed-delivery delays, falling back to the pool of all
    suppliers, then to no delay.

  It sits beside the deterministic projection and never replaces it. It runs inside the existing analysis run (no
  new infrastructure) and is stored in one nullable JSON column (migration `0024`). Its probabilities are labelled
  as not calibrated unless a backtest on the item's own history says otherwise. Details:
  [methodology/probabilistic-stockout.md](methodology/probabilistic-stockout.md).
- **Alternatives rejected for stockouts.** Three were considered:
  - Parametric demand (normal or Poisson) was rejected, because it would impose a shape the data may not have; it
    also handles intermittent demand badly and can produce negative demand.
  - A separate run type and results table was rejected, because the simulation needs exactly the inputs and
    lifecycle of a stockout analysis.
  - Adapting the replenishment-policy Monte Carlo was rejected, because it simulates order policies, not the
    projection's receipt and stockout definitions. A property test instead pins the simulation's path to
    `calc.project_series`.
