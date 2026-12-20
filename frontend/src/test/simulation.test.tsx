import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SimulationPanel } from "../components/inventory/SimulationPanel";
import type { Simulation } from "../lib/inventoryTypes";
import { tokenStore } from "../lib/registryApi";
import { jsonResponse } from "./fixtures";

// All data below is SYNTHETIC test data.
afterEach(() => {
  vi.restoreAllMocks();
  tokenStore.clear();
});

const settings = { iterations: 400, seed: 5, history_days: 90, min_history_days: 28, block_days: 7, recency_half_life_days: null, demand_uncertainty: true, delivery_uncertainty: true, min_delivery_observations: 8, probability_windows: [7, 14, 30], percentiles: [0.1, 0.25, 0.5, 0.75, 0.9], min_stockout_events: 20, alert_probability: 0.2 };
const bands = Array.from({ length: 31 }, (_, d) => ({ day: d, p10: Math.max(0, 100 - 12 * d), p50: Math.max(0, 100 - 10 * d), p90: Math.max(0, 100 - 8 * d), mean: Math.max(0, 100 - 10 * d) }));

const sim: Simulation = {
  method: "stk-mc-1",
  label: "SIMULATED",
  status: "OK",
  settings,
  calibration_note: "These probabilities have not been checked against outcomes.",
  horizon_days: 30,
  opening: 100,
  as_of_date: "2026-12-20",
  history: { kind: "CONSUMPTION", start: "2026-09-21", end: "2026-12-20", covered_days: 90, periods: 90, mean_daily: 10, zero_share: 0.1, deterministic_rate_per_day: 10 },
  delivery: { receipts: [{ reference: "PO-1", supplier_id: 3, expected_day: 5, quantity: 200, delay_source: "POOLED", delay_observations: 12, own_supplier_observations: 2 }], varied: true },
  probability_by_window: {
    "7": { probability: 0.05, count: 20, iterations: 400, standard_error: 0.0109 },
    "14": { probability: 0.4, count: 160, iterations: 400, standard_error: 0.0245 },
    "30": { probability: 0.7, count: 280, iterations: 400, standard_error: 0.0229 },
  },
  probability_within_horizon: 0.7,
  probability_no_stockout: 0.3,
  risk_class: "HIGH",
  risk_note: "Risk classes are fixed cut-offs.",
  timing_percentiles: [
    { q: 0.1, status: "OK", day: 7, date: "2026-12-27" },
    { q: 0.5, status: "OK", day: 15, date: "2027-01-04" },
    { q: 0.9, status: "BEYOND_HORIZON", day: null, date: null },
  ],
  stockout_day_histogram: [{ day: 7, count: 20 }, { day: 10, count: 140 }, { day: 15, count: 120 }],
  inventory_bands: bands,
  ending_inventory: { mean: 12, p10: 0, p50: 0, p90: 40 },
  minimum_inventory: { mean: 3, p10: 0, p50: 0, p90: 20 },
  expected_shortage: 31.5,
  probability_shortage: { probability: 0.69, count: 276, iterations: 400, standard_error: 0.02 },
  probability_below_safety_stock: { probability: 0.9, count: 360, iterations: 400, standard_error: 0.015 },
  varied: { demand: true, delivery: true },
  decomposition: { demand_only: 0.2, delivery_only: 0.6, combined: 0.7, dominant: "DELIVERY", note: "One-at-a-time sensitivity, not a causal attribution." },
  deterministic: { stockout_within_day: 30, simulated_probability_by_that_day: 0.7 },
  recommendations: [{ rule: "DELIVERY_TIMING_DOMINATES", action: "Confirm the dates of the counted receipts with the supplier and consider expediting.", rationale: "Varying only receipt timing gives 60%.", evidence: {} }],
  explanation: "In 400 simulated paths, 70% ran out of stock within 30 days (HIGH).",
  assumptions: ["Demand is resampled in blocks of 7 consecutive recorded days."],
};

describe("simulation panel", () => {
  it("shows probabilities, censored timing, sensitivity, suggestions and limits", () => {
    render(<SimulationPanel sim={sim} unit="EA" deterministic={bands.map((b) => b.p50)} safetyStock={20} productId={1} facilityId={2} />);
    expect(screen.getByText(/± 4.5% simulation error/)).toBeTruthy();
    expect(screen.queryByText(/rule-of-three|at 95% \(all/)).toBeNull();
    expect(screen.getByText(/In 400 simulated paths, 70% ran out of stock/)).toBeTruthy();
    expect(screen.getAllByText("2027-01-04").length).toBe(2); // median stat hint and the percentile table
    expect(screen.getByText("beyond the horizon")).toBeTruthy();
    expect(screen.getByText(/receipt timing varied alone: 60%/)).toBeTruthy();
    expect(screen.getByText(/not a causal attribution/)).toBeTruthy();
    expect(screen.getByText(/Confirm the dates of the counted receipts/)).toBeTruthy();
    expect(screen.getByText("all suppliers (too few for this one)")).toBeTruthy();
    expect(screen.getByRole("img", { name: /Simulated inventory in EA/ })).toBeTruthy();
    expect(screen.getByRole("img", { name: /280 of 400 paths stock out within 30 days; 120 do not/ })).toBeTruthy();
    expect(screen.getByText(/have not been checked against outcomes/)).toBeTruthy();
  });

  it("shows a bound, not a zero error, when every path stocks out", () => {
    const all = { probability: 1, count: 400, iterations: 400, standard_error: 0 };
    render(<SimulationPanel sim={{ ...sim, probability_within_horizon: 1, probability_by_window: { "30": all } }} unit="EA" deterministic={null} safetyStock={null} productId={1} facilityId={2} />);
    expect(screen.getAllByText("above 99.3% at 95% (all 400 paths)").length).toBe(2);
    expect(screen.queryByText(/± 0.0%/)).toBeNull();
  });

  it("explains why a simulation is unavailable", () => {
    render(<SimulationPanel sim={{ ...sim, status: "INSUFFICIENT_HISTORY", reason: "Needs 28 covered days; has 12." }} unit="EA" deterministic={null} safetyStock={null} productId={1} facilityId={2} />);
    expect(screen.getByText(/Not available: Needs 28 covered days; has 12./)).toBeTruthy();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("runs a backtest and labels synthetic validation", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(() =>
      Promise.resolve(
        jsonResponse({
          status: "OK", scope: "demand model only; no receipts", horizon_days: 30, origins: 5, cases: 25, iterations: 300, brier_score: 0.12,
          brier_score_deterministic: 0.3, base_rate: 0.4, reliability: [{ from: 0, to: 0.1, cases: 10, mean_probability: 0.02, observed_frequency: 0 }],
          note: "Cases overlap.", validation: "SYNTHETIC", validation_note: "Synthetic data says nothing about calibration on real operations.", covered_days: 120,
        }),
      ),
    );
    render(<SimulationPanel sim={sim} unit="EA" deterministic={null} safetyStock={null} productId={1} facilityId={2} />);
    await userEvent.click(screen.getByRole("button", { name: "Run backtest" }));
    const res = await screen.findByTestId("backtest-result");
    expect(res.textContent).toMatch(/Validation: synthetic data/);
    expect(res.textContent).toMatch(/all history weighted equally0.12/);
    expect(res.textContent).toMatch(/Deterministic projection \(0 or 1\)0.3/);
    expect(res.textContent).toMatch(/scored about the same on this item/);
    const urls = fetchSpy.mock.calls.map((c) => new URL(String(c[0])));
    expect(urls.map((u) => u.pathname)).toEqual(["/api/v1/inventory/demand/stockout-backtest", "/api/v1/inventory/demand/stockout-backtest"]);
    expect(urls[0]?.searchParams.get("product_id")).toBe("1");
    expect(urls[0]?.searchParams.get("horizon_days")).toBe("30");
    expect(urls[0]?.searchParams.get("recency_half_life_days")).toBeNull();
    expect(urls[1]?.searchParams.get("recency_half_life_days")).toBe("28");
  });
});
