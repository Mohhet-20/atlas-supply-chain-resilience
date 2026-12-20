import { expect, type Page } from "@playwright/test";

export const USER = process.env.ATLAS_E2E_USERNAME ?? "e2e-admin";
export const PASSWORD = process.env.ATLAS_E2E_PASSWORD ?? "Synthetic-E2E-Pass-Phrase-41!";

/** Sign in through the real login form. The token lives in sessionStorage, so each test signs in once. */
export async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Username").fill(USER);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText(/Signed in as/)).toBeVisible();
}

/** Collect uncaught page errors, console errors and Content-Security-Policy violations so a test can assert none
 * occurred. The app is served with the production CSP (frontend/csp.ts), so a violation is a real defect. */
export function trackErrors(page: Page): string[] {
  const errors: string[] = [];
  void page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (e) =>
      console.error(`csp-violation: ${e.violatedDirective} ${e.blockedURI}`),
    );
  });
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(`console: ${m.text()}`);
  });
  return errors;
}

/** Every page of the app with the heading it must render. */
export const ROUTES: [string, RegExp][] = [
  ["/", /Overview/], ["/analytics", /Enterprise dashboard/], ["/alerting", /Alert & incident/],
  ["/suppliers", /Suppliers/], ["/facilities", /Facilities/], ["/products", /Products/], ["/network", /Network overview/],
  ["/network/explorer", /Network explorer/], ["/network/vulnerability", /Network vulnerability/], ["/anomalies", /Anomalies/], ["/registry", /Registry/], ["/quality", /Data quality/], ["/data", /Data operations/],
  ["/risk", /Supplier risk/], ["/scenarios", /Scenario Studio/], ["/impact", /Cascading Impact/], ["/inventory", /Inventory & Stockout/],
  ["/forecast", /Demand Forecasting/], ["/leadtime", /Delivery Intelligence/], ["/models", /Model Evaluation/],
  ["/transport", /Transportation/], ["/sourcing", /Sourcing/], ["/replenishment", /Inventory Intelligence/],
  ["/resilience", /Resilience Optimization/], ["/decision", /Decision Center/], ["/integrations", /Integrations/], ["/admin", /Administration/],
];

/** Start a stockout analysis with the probabilistic simulation through the UI and open the controller's finding. */
export async function openSimulatedFinding(page: Page) {
  await page.goto("/inventory/analyses");
  await page.getByLabel(/Add a probabilistic simulation/).check();
  await page.getByLabel(/^Paths/).fill("300");
  await page.getByLabel(/^Seed/).fill("7");
  await page.getByRole("button", { name: "Run baseline analysis" }).click();
  await expect(page).toHaveURL(/\/inventory\/analyses\/\d+$/);
  const details = page.getByRole("button", { name: /Show details for DEMO Controller Unit/ });
  await expect(async () => {
    await page.reload(); // the analysis runs in the background; its findings appear when it finishes
    await expect(details).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 60_000 });
  await details.click();
  await expect(page.getByTestId("simulation-panel")).toBeVisible();
}
