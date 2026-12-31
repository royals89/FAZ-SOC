import { defineConfig } from "@playwright/test";

// End-to-end tests drive the built interface against the REAL backend started by scripts/dev/ui_stack.py
// (dev-only identity provider + DEMO DATA). Start that stack first; see scripts/dev/run-ui-e2e.sh.
export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  use: { baseURL: process.env.SOC_E2E_URL ?? "http://127.0.0.1:4173", trace: "off", ignoreHTTPSErrors: !!process.env.SOC_E2E_INSECURE_TLS, viewport: { width: 1440, height: 900 } },
});
