import { useCallback, useState } from "react";
import { Link } from "react-router-dom";
import { PageHeader } from "../components/PageHeader";
import { StatCard } from "../components/StatCard";
import { EmptyState, ErrorState, LoadingState } from "../components/States";
import { useRegistryApi } from "../lib/useRegistry";
import { anomalyApi, type AnomalyReport, type AnomalyScore, type DemandAnomaly, type LeadTimeAnomaly } from "../lib/vulnerabilityApi";

const fmt = (x: number | null, d = 1) => (x === null ? "n/a" : x.toFixed(d));
const zText = (a: AnomalyScore) => (a.z === null ? "constant history" : fmt(a.z, 1));

function Summary<T>({ r, unit }: { r: AnomalyReport<T>; unit: string }) {
  return (
    <div className="grid gap-4 sm:grid-cols-3">
      <StatCard label="Anomalies" value={r.summary.anomalies} hint={`${r.summary.high} high, ${r.summary.low} low`} />
      <StatCard label="Values scored" value={r.summary.values_scored} hint={`across ${r.summary.series} series`} />
      <StatCard label="Rule" value={`|z| ≥ ${r.params.threshold}`} hint={`vs. the previous ${r.params.window} ${unit} (at least ${r.params.min_history})`} />
    </div>
  );
}

function LeadTimeTable({ rows }: { rows: LeadTimeAnomaly[] }) {
  if (!rows.length)
    return <EmptyState title="No unusual lead times">Every scored delivery is within the threshold of its supplier's recent history.</EmptyState>;
  return (
    <div className="panel overflow-x-auto">
      <table className="tbl">
        <caption>Deliveries with an unusual order-to-receipt lead time (calendar days)</caption>
        <thead>
          <tr>
            <th scope="col">Order</th>
            <th scope="col">Supplier</th>
            <th scope="col">Completed</th>
            <th scope="col" className="num">
              Lead time
            </th>
            <th scope="col" className="num">
              Usual (median)
            </th>
            <th scope="col" className="num">
              Modified z
            </th>
            <th scope="col">Direction</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((a) => (
            <tr key={`${a.delivery_ref}-${a.product_id}`}>
              <td>{a.delivery_ref}</td>
              <td>{a.supplier_id ? <Link to={`/suppliers/${a.supplier_id}`}>{a.supplier_name ?? `Supplier ${a.supplier_id}`}</Link> : "Unknown"}</td>
              <td>{a.completed_at?.slice(0, 10) ?? "n/a"}</td>
              <td className="num">{fmt(a.value)}</td>
              <td className="num">{fmt(a.baseline_median)}</td>
              <td className="num">{zText(a)}</td>
              <td>{a.direction === "HIGH" ? "Slower than usual" : "Faster than usual"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DemandTable({ rows }: { rows: DemandAnomaly[] }) {
  if (!rows.length)
    return <EmptyState title="No unusual demand periods">Every scored period is within the threshold of its series' recent history.</EmptyState>;
  return (
    <div className="panel overflow-x-auto">
      <table className="tbl">
        <caption>Demand periods with an unusual quantity</caption>
        <thead>
          <tr>
            <th scope="col">Product</th>
            <th scope="col">Facility</th>
            <th scope="col">Period</th>
            <th scope="col" className="num">
              Quantity
            </th>
            <th scope="col" className="num">
              Usual (median)
            </th>
            <th scope="col" className="num">
              Modified z
            </th>
            <th scope="col">Series</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((a) => (
            <tr key={`${a.product_id}-${a.facility_id}-${a.kind}-${a.period_start}`}>
              <td>
                <Link to={`/products/${a.product_id}`}>{a.product_name ?? `Product ${a.product_id}`}</Link>
              </td>
              <td>
                <Link to={`/facilities/${a.facility_id}`}>{a.facility_name ?? `Facility ${a.facility_id}`}</Link>
              </td>
              <td>{a.period_start}</td>
              <td className="num">
                {fmt(a.value, 0)} {a.unit}
              </td>
              <td className="num">{fmt(a.baseline_median, 0)}</td>
              <td className="num">{zText(a)}</td>
              <td>
                {a.kind.toLowerCase()}
                {a.intermittent ? ", intermittent (compared with earlier non-zero periods)" : ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function AnomaliesPage() {
  const [tab, setTab] = useState<"lead" | "demand">("lead");
  const lead = useRegistryApi(useCallback((s: AbortSignal) => anomalyApi.leadTime({ limit: 100 }, s), []));
  const demand = useRegistryApi(useCallback((s: AbortSignal) => anomalyApi.demand({ limit: 100 }, s), []));
  const cur = tab === "lead" ? lead : demand;
  return (
    <>
      <PageHeader
        title="Anomalies"
        subtitle="Values that are unusual against the same series' own earlier values (robust modified z-score). An anomaly is a prompt to look, not a disruption or a data error."
      />
      <div role="tablist" aria-label="Anomaly source" className="mb-4 flex gap-2">
        <button type="button" role="tab" aria-selected={tab === "lead"} className="btn" onClick={() => setTab("lead")}>
          Delivery lead times
        </button>
        <button type="button" role="tab" aria-selected={tab === "demand"} className="btn" onClick={() => setTab("demand")}>
          Demand
        </button>
      </div>
      {cur.loading ? <LoadingState label="Scoring…" /> : null}
      {cur.error ? <ErrorState error={cur.error} onRetry={cur.reload} /> : null}
      {tab === "lead" && lead.data ? (
        <div role="tabpanel" className="space-y-6">
          <Summary r={lead.data} unit="deliveries" />
          <LeadTimeTable rows={lead.data.anomalies} />
          <Limitations items={lead.data.limitations} />
        </div>
      ) : null}
      {tab === "demand" && demand.data ? (
        <div role="tabpanel" className="space-y-6">
          <Summary r={demand.data} unit="periods" />
          <DemandTable rows={demand.data.anomalies} />
          <Limitations items={demand.data.limitations} />
        </div>
      ) : null}
    </>
  );
}

function Limitations({ items }: { items: string[] }) {
  return (
    <section className="panel p-4 text-sm">
      <h2 className="mt-0 text-base">Limitations</h2>
      <ul className="mb-0 pl-4 text-(--color-muted)">
        {items.map((l) => (
          <li key={l}>{l}</li>
        ))}
      </ul>
    </section>
  );
}
