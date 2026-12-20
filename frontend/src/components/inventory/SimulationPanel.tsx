import { useState } from "react";
import { ApiError } from "../../lib/api";
import { inventoryApi } from "../../lib/inventoryApi";
import type { Backtest, SimBand, Simulation } from "../../lib/inventoryTypes";
import { Stat, num } from "./Bits";

const pct = (p: number | null | undefined, digits = 0) => (p == null ? "—" : `${(p * 100).toFixed(digits)}%`);
/** Simulation noise for a share. At 0 or n of n the binomial error is zero, which would overstate certainty, so the
 * rule-of-three 95% bound (3/n) is shown instead. */
function simError(p: { count: number; iterations: number; standard_error: number }) {
  if (p.count === 0) return `below ${pct(3 / p.iterations, 1)} at 95% (none of ${p.iterations} paths)`;
  if (p.count === p.iterations) return `above ${pct(1 - 3 / p.iterations, 1)} at 95% (all ${p.iterations} paths)`;
  return `± ${pct(1.96 * p.standard_error, 1)} simulation error (95%)`;
}
const RISK_LABEL: Record<string, string> = { HIGH: "High", ELEVATED: "Elevated", LOW: "Low", MINIMAL: "Minimal" };

function BandChart({ bands, deterministic, unit, safetyStock }: { bands: SimBand[]; deterministic: number[] | null; unit: string; safetyStock: number | null }) {
  const [hover, setHover] = useState<number | null>(null);
  const W = 640;
  const H = 240;
  const m = { l: 52, r: 12, t: 12, b: 30 };
  const days = Math.max(1, bands.length - 1);
  const top = Math.max(1, ...bands.map((b) => b.p90), ...(deterministic ?? []), safetyStock ?? 0);
  const x = (d: number) => m.l + (d / days) * (W - m.l - m.r);
  const y = (v: number) => m.t + (1 - v / top) * (H - m.t - m.b);
  const line = (vals: number[]) => vals.map((v, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const area = `${bands.map((b, i) => `${i === 0 ? "M" : "L"}${x(b.day).toFixed(1)},${y(b.p90).toFixed(1)}`).join(" ")} ${[...bands].reverse().map((b) => `L${x(b.day).toFixed(1)},${y(b.p10).toFixed(1)}`).join(" ")} Z`;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * top);
  const hb = hover != null ? bands[hover] : null;
  const label = `Simulated inventory in ${unit}: median and 10th to 90th percentile band over ${days} days${deterministic ? ", with the deterministic projection for comparison" : ""}. Simulated values, not observations.`;
  return (
    <figure className="m-0 space-y-2">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label} className="w-full max-w-3xl" onMouseLeave={() => setHover(null)}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={m.l} x2={W - m.r} y1={y(t)} y2={y(t)} stroke="var(--color-line)" strokeWidth="1" />
            <text x={m.l - 6} y={y(t) + 4} textAnchor="end" fontSize="10" fill="var(--color-muted)">{Number(t.toFixed(0)).toLocaleString("en-US")}</text>
          </g>
        ))}
        {[0, Math.round(days / 2), days].map((d) => (
          <text key={d} x={x(d)} y={H - 10} textAnchor={d === days ? "end" : d === 0 ? "start" : "middle"} fontSize="10" fill="var(--color-muted)">day {d}</text>
        ))}
        <path d={area} fill="#6cb6ff" fillOpacity="0.22" stroke="none" />
        {safetyStock != null ? <line x1={m.l} x2={W - m.r} y1={y(safetyStock)} y2={y(safetyStock)} stroke="#f5b942" strokeDasharray="2 3" /> : null}
        {deterministic ? <path d={line(deterministic)} fill="none" stroke="#5fd39a" strokeWidth="2" strokeDasharray="6 4" /> : null}
        <path d={line(bands.map((b) => b.p50))} fill="none" stroke="#6cb6ff" strokeWidth="2" />
        {hb ? (
          <g pointerEvents="none">
            <line x1={x(hb.day)} x2={x(hb.day)} y1={m.t} y2={H - m.b} stroke="var(--color-muted)" strokeWidth="1" />
            <circle cx={x(hb.day)} cy={y(hb.p50)} r="4" fill="#6cb6ff" stroke="var(--color-ink-800)" strokeWidth="2" />
          </g>
        ) : null}
        {bands.map((b) => (
          <rect key={b.day} x={x(b.day) - (W - m.l - m.r) / days / 2} y={m.t} width={(W - m.l - m.r) / days} height={H - m.t - m.b} fill="transparent" onMouseEnter={() => setHover(b.day)} />
        ))}
      </svg>
      <p className="m-0 min-h-4 text-xs tabular-nums" aria-live="polite">
        {hb ? `Day ${hb.day}: median ${num(hb.p50, unit)}, 10th–90th percentile ${num(hb.p10)}–${num(hb.p90)}, mean ${num(hb.mean)}${deterministic ? `; deterministic ${num(deterministic[hb.day])}` : ""}` : "Point at the chart to read a day."}
      </p>
      <figcaption className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-(--color-muted)">
        <span><span style={{ color: "#6cb6ff" }}>━</span> Simulated median</span>
        <span><span style={{ color: "#6cb6ff", opacity: 0.6 }}>█</span> Simulated 10th–90th percentile</span>
        {deterministic ? <span><span style={{ color: "#5fd39a" }}>╌</span> Deterministic projection</span> : null}
        {safetyStock != null ? <span><span style={{ color: "#f5b942" }}>⋯</span> Safety stock (policy)</span> : null}
      </figcaption>
      <details>
        <summary className="cursor-pointer text-xs">Table view of the band</summary>
        <div className="max-h-60 overflow-auto">
          <table className="tbl text-xs">
            <caption className="sr-only">Simulated inventory percentiles by day</caption>
            <thead><tr><th className="num">Day</th><th className="num">10th</th><th className="num">Median</th><th className="num">90th</th><th className="num">Mean</th>{deterministic ? <th className="num">Deterministic</th> : null}</tr></thead>
            <tbody>
              {bands.map((b) => (
                <tr key={b.day}><td className="num">{b.day}</td><td className="num">{num(b.p10)}</td><td className="num">{num(b.p50)}</td><td className="num">{num(b.p90)}</td><td className="num">{num(b.mean)}</td>{deterministic ? <td className="num">{num(deterministic[b.day])}</td> : null}</tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

function TimingChart({ hist, horizon, iterations }: { hist: { day: number; count: number }[]; horizon: number; iterations: number }) {
  const W = 640;
  const H = 140;
  const m = { l: 40, r: 12, t: 8, b: 26 };
  const top = Math.max(1, ...hist.map((h) => h.count));
  const bw = (W - m.l - m.r) / (horizon + 1);
  const x = (d: number) => m.l + d * bw;
  const y = (c: number) => m.t + (1 - c / top) * (H - m.t - m.b);
  const out = hist.reduce((a, h) => a + h.count, 0);
  return (
    <figure className="m-0 space-y-1">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Simulated stockout day: ${out} of ${iterations} paths stock out within ${horizon} days; ${iterations - out} do not.`} className="w-full max-w-3xl">
        <line x1={m.l} x2={W - m.r} y1={H - m.b} y2={H - m.b} stroke="var(--color-line)" />
        {hist.map((h) => {
          const w = Math.max(1, bw - 2);
          const yy = y(h.count);
          const hh = H - m.b - yy;
          const r = Math.min(4, w / 2, hh);
          return (
            <path key={h.day} d={`M${x(h.day) + 1},${H - m.b} V${yy + r} Q${x(h.day) + 1},${yy} ${x(h.day) + 1 + r},${yy} H${x(h.day) + 1 + w - r} Q${x(h.day) + 1 + w},${yy} ${x(h.day) + 1 + w},${yy + r} V${H - m.b} Z`} fill="#ff9f6b">
              <title>{`Day ${h.day}: ${h.count} of ${iterations} paths (${pct(h.count / iterations, 1)})`}</title>
            </path>
          );
        })}
        {[0, Math.round(horizon / 2), horizon].map((d) => (
          <text key={d} x={x(d) + bw / 2} y={H - 8} textAnchor={d === horizon ? "end" : "middle"} fontSize="10" fill="var(--color-muted)">day {d}</text>
        ))}
        <text x={m.l - 6} y={m.t + 8} textAnchor="end" fontSize="10" fill="var(--color-muted)">{top}</text>
      </svg>
      <figcaption className="text-xs text-(--color-muted)">Paths that stock out, by first stockout day (point at a bar for its count). {iterations - out} of {iterations} paths do not stock out within the horizon and are not drawn.</figcaption>
    </figure>
  );
}

function Reliability({ res, label }: { res: Backtest; label: string }) {
  return (
    <table className="tbl">
      <caption className="text-left text-xs text-(--color-muted)">Reliability, {label}: simulated probability against observed frequency</caption>
      <thead><tr><th>Simulated probability</th><th className="num">Cases</th><th className="num">Mean simulated</th><th className="num">Observed</th></tr></thead>
      <tbody>
        {(res.reliability ?? []).map((b) => (
          <tr key={b.from}><td>{pct(b.from)}–{pct(b.to)}</td><td className="num">{b.cases}</td><td className="num">{pct(b.mean_probability)}</td><td className="num">{pct(b.observed_frequency)}</td></tr>
        ))}
      </tbody>
    </table>
  );
}

/** Backtests the demand model on the item's own history: once unweighted, once with recency weighting, so the user can
 * see which demand assumption has scored better on this item. */
function BacktestBlock({ productId, facilityId, horizon, halfLife }: { productId: number; facilityId: number; horizon: number; halfLife: number }) {
  const [res, setRes] = useState<{ plain: Backtest; recent: Backtest }>();
  const [err, setErr] = useState<string>();
  const [busy, setBusy] = useState(false);
  const h = Math.min(30, Math.max(7, horizon));
  const run = async () => {
    setBusy(true);
    setErr(undefined);
    try {
      const base = { product_id: productId, facility_id: facilityId, horizon_days: h, iterations: 300 };
      const plain = await inventoryApi.backtest(base);
      const recent = await inventoryApi.backtest({ ...base, recency_half_life_days: halfLife });
      setRes({ plain, recent });
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Unexpected error.");
    } finally {
      setBusy(false);
    }
  };
  const p = res?.plain;
  const r = res?.recent;
  const better = p?.brier_score != null && r?.brier_score != null ? (r.brier_score < p.brier_score - 0.005 ? "recent" : p.brier_score < r.brier_score - 0.005 ? "plain" : "similar") : null;
  return (
    <div className="space-y-1">
      <h4 className="m-0 text-sm">Backtest on this item's history</h4>
      <p className="m-0 text-xs text-(--color-muted)">Replays recorded demand from past dates, using only what was known at each date, and scores the simulated probability of a stockout within {h} days, with all history weighted equally and with recent history weighted more (half-life {halfLife} days). Tests the demand model only (no receipts).</p>
      <button type="button" className="btn" disabled={busy} onClick={() => void run()}>{busy ? "Running backtest…" : "Run backtest"}</button>
      {err ? <p role="alert" className="m-0 text-xs text-(--color-danger)">{err}</p> : null}
      {p && p.status !== "OK" ? <p className="m-0 text-xs">Not enough history: {p.note ?? "too few covered days"} ({p.covered_days} covered days).</p> : null}
      {p && r && p.status === "OK" && r.status === "OK" ? (
        <div className="space-y-1 text-xs" data-testid="backtest-result">
          <p className="m-0">
            <strong>Validation: {p.validation === "SYNTHETIC" ? "synthetic data" : "recorded data"}</strong> · {p.cases} cases from {p.origins} origins · stockouts occurred in {pct(p.base_rate)} of cases
          </p>
          <table className="tbl">
            <caption className="text-left text-xs text-(--color-muted)">Brier score by demand assumption (lower is better)</caption>
            <thead><tr><th>Demand assumption</th><th className="num">Brier score</th></tr></thead>
            <tbody>
              <tr><td>Simulation, all history weighted equally</td><td className="num">{num(p.brier_score)}</td></tr>
              <tr><td>Simulation, recent history weighted (half-life {halfLife} days)</td><td className="num">{num(r.brier_score)}</td></tr>
              <tr><td>Deterministic projection (0 or 1)</td><td className="num">{num(p.brier_score_deterministic)}</td></tr>
            </tbody>
          </table>
          <p className="m-0">
            {better === "recent" ? "Weighting recent history scored better on this item: its demand level has likely shifted." : better === "plain" ? "Weighting all history equally scored better on this item." : "The two simulations scored about the same on this item."} A single item's backtest is noisy; cases from neighbouring dates overlap.
          </p>
          <details>
            <summary className="cursor-pointer">Reliability tables</summary>
            <Reliability res={p} label="all history weighted equally" />
            <Reliability res={r} label={`recent history weighted (half-life ${halfLife} days)`} />
          </details>
          <p className="m-0 text-(--color-muted)">{p.validation_note} {p.note}</p>
        </div>
      ) : null}
    </div>
  );
}

export function SimulationPanel({ sim, unit, deterministic, safetyStock, productId, facilityId }: { sim: Simulation; unit: string; deterministic: number[] | null; safetyStock: number | null; productId: number; facilityId: number }) {
  if (sim.status !== "OK") {
    return (
      <div className="space-y-1" data-testid="simulation-panel">
        <h4 className="m-0 text-sm">Probabilistic simulation (simulated)</h4>
        <p className="m-0 text-xs">Not available: {sim.reason}</p>
        {sim.status === "INSUFFICIENT_HISTORY" ? <BacktestBlock productId={productId} facilityId={facilityId} horizon={14} halfLife={sim.settings?.recency_half_life_days ?? 28} /> : null}
      </div>
    );
  }
  const horizon = sim.horizon_days ?? 0;
  const med = sim.timing_percentiles?.find((p) => p.q === 0.5);
  const ph = sim.probability_by_window?.[String(horizon)];
  const sb = sim.probability_below_safety_stock;
  return (
    <div className="space-y-3" data-testid="simulation-panel">
      <h4 className="m-0 text-sm">Probabilistic simulation (simulated, {sim.method}, {sim.settings.iterations} paths, seed {sim.settings.seed})</h4>
      <p className="m-0">{sim.explanation}</p>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label={`Stockout within ${horizon} days`} value={<>{pct(sim.probability_within_horizon)}{ph ? <span className="block text-xs font-normal text-(--color-muted)">{simError(ph)}</span> : null}</>} />
        <Stat label="Risk class (heuristic)" value={RISK_LABEL[sim.risk_class ?? ""] ?? "—"} />
        <Stat label="Median stockout" value={<>{med?.status === "OK" ? `day ${med.day}` : med?.status === "BEYOND_HORIZON" ? "beyond horizon" : "too few stockouts"}{med?.date ? <span className="block text-xs font-normal text-(--color-muted)">{med.date}</span> : null}</>} />
        <Stat label="No stockout in horizon" value={pct(sim.probability_no_stockout)} />
      </div>
      <table className="tbl text-xs">
        <caption className="text-left text-xs text-(--color-muted)">Probability of a stockout within each window</caption>
        <thead><tr><th>Within</th><th className="num">Probability</th><th className="num">Paths</th><th className="num">Simulation error (1 s.e.)</th></tr></thead>
        <tbody>
          {Object.entries(sim.probability_by_window ?? {}).map(([w, p]) => (
            <tr key={w}><td>{w} days</td><td className="num">{pct(p.probability, 1)}</td><td className="num">{p.count} / {p.iterations}</td><td className="num">{p.count === 0 || p.count === p.iterations ? simError(p) : pct(p.standard_error, 1)}</td></tr>
          ))}
        </tbody>
      </table>
      <div>
        <h5 className="m-0 text-xs font-semibold">Simulated inventory</h5>
        {sim.inventory_bands ? <BandChart bands={sim.inventory_bands} deterministic={deterministic} unit={unit} safetyStock={safetyStock} /> : null}
      </div>
      <div>
        <h5 className="m-0 text-xs font-semibold">When stockouts happen</h5>
        <TimingChart hist={sim.stockout_day_histogram ?? []} horizon={horizon} iterations={sim.settings.iterations} />
        <table className="tbl text-xs">
          <caption className="sr-only">Stockout day percentiles</caption>
          <thead><tr><th>Percentile</th><th>Stockout day</th><th>Date</th></tr></thead>
          <tbody>
            {(sim.timing_percentiles ?? []).map((p) => (
              <tr key={p.q}>
                <td>{Math.round(p.q * 100)}th</td>
                <td>{p.status === "OK" ? p.day : p.status === "BEYOND_HORIZON" ? "beyond the horizon" : `not reported (fewer than ${sim.settings.min_stockout_events} simulated stockouts)`}</td>
                <td>{p.date ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <dl className="m-0 grid gap-x-6 gap-y-1 text-xs sm:grid-cols-2">
        <div><dt className="inline text-(--color-muted)">Ending inventory (median, 10th–90th): </dt><dd className="inline tabular-nums">{num(sim.ending_inventory?.p50, unit)} ({num(sim.ending_inventory?.p10)}–{num(sim.ending_inventory?.p90)})</dd></div>
        <div><dt className="inline text-(--color-muted)">Expected ending inventory: </dt><dd className="inline tabular-nums">{num(sim.ending_inventory?.mean, unit)}</dd></div>
        <div><dt className="inline text-(--color-muted)">Lowest inventory in horizon (median): </dt><dd className="inline tabular-nums">{num(sim.minimum_inventory?.p50, unit)}</dd></div>
        <div><dt className="inline text-(--color-muted)">Expected unmet demand: </dt><dd className="inline tabular-nums">{num(sim.expected_shortage, unit)}</dd></div>
        <div><dt className="inline text-(--color-muted)">Falls to safety stock or below: </dt><dd className="inline tabular-nums">{sb ? pct(sb.probability) : "no safety stock configured"}</dd></div>
        <div><dt className="inline text-(--color-muted)">Deterministic stockout day: </dt><dd className="inline tabular-nums">{sim.deterministic?.stockout_within_day ?? "none in horizon"}{sim.deterministic?.simulated_probability_by_that_day != null ? ` (simulated paths out by then: ${pct(sim.deterministic.simulated_probability_by_that_day)})` : ""}</dd></div>
      </dl>
      {sim.decomposition ? (
        <div className="text-xs">
          <h5 className="m-0 font-semibold">Which uncertainty matters more (sensitivity)</h5>
          <p className="m-0">Demand varied alone: {pct(sim.decomposition.demand_only)} · receipt timing varied alone: {pct(sim.decomposition.delivery_only)} · both: {pct(sim.decomposition.combined)}.</p>
          <p className="m-0 text-(--color-muted)">{sim.decomposition.note}</p>
        </div>
      ) : (
        <p className="m-0 text-xs text-(--color-muted)">Varied: {sim.varied?.demand ? "demand" : ""}{sim.varied?.demand && sim.varied?.delivery ? " and " : ""}{sim.varied?.delivery ? "receipt timing" : ""}{!sim.varied?.demand && !sim.varied?.delivery ? "nothing (both sources fixed)" : ""}. The sensitivity split needs both sources varied.</p>
      )}
      {sim.recommendations && sim.recommendations.length > 0 ? (
        <div className="text-xs">
          <h5 className="m-0 font-semibold">Suggestions (rule-based; nothing is ordered or changed)</h5>
          <ul className="m-0 pl-5">
            {sim.recommendations.map((r) => <li key={r.rule}><strong>{r.action}</strong> {r.rationale}</li>)}
          </ul>
        </div>
      ) : null}
      {sim.delivery && sim.delivery.receipts.length > 0 ? (
        <table className="tbl text-xs">
          <caption className="text-left text-xs text-(--color-muted)">Receipt timing used by the simulation</caption>
          <thead><tr><th>Receipt</th><th className="num">Expected day</th><th className="num">Quantity</th><th>Delay drawn from</th><th className="num">Supplier deliveries on record</th></tr></thead>
          <tbody>
            {sim.delivery.receipts.map((r, i) => (
              <tr key={`${r.reference}-${i}`}><td>{r.reference ?? "—"}</td><td className="num">{r.expected_day}</td><td className="num">{num(r.quantity)}</td><td>{r.delay_source === "SUPPLIER" ? "this supplier" : r.delay_source === "POOLED" ? "all suppliers (too few for this one)" : "no delay (too few deliveries)"}</td><td className="num">{r.own_supplier_observations}</td></tr>
            ))}
          </tbody>
        </table>
      ) : null}
      <details>
        <summary className="cursor-pointer text-xs">How this was simulated, and its limits</summary>
        <ul className="m-0 mt-1 pl-5 text-xs">
          {(sim.assumptions ?? []).map((a) => <li key={a}>{a}</li>)}
          <li>{sim.risk_note}</li>
          <li>{sim.calibration_note}</li>
          {sim.recency ? <li>Recent history is weighted more: half-life {sim.recency.half_life_days} days, so about {num(sim.recency.effective_start_positions)} of {sim.recency.start_positions} block starting points carry the weight.</li> : <li>All recorded history is weighted equally.</li>}
          {sim.history ? <li>Demand history: {sim.history.covered_days} covered days of {sim.history.kind}, mean {num(sim.history.mean_daily)} {unit}/day ({pct(sim.history.zero_share)} zero days); the deterministic rate is {num(sim.history.deterministic_rate_per_day ?? null)} {unit}/day.</li> : null}
        </ul>
      </details>
      <BacktestBlock productId={productId} facilityId={facilityId} horizon={horizon} halfLife={sim.settings.recency_half_life_days ?? 28} />
    </div>
  );
}
