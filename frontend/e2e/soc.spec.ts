import { expect, test } from "@playwright/test";
import { heading, sessionFor, signIn } from "./helpers";

const PAGES: [string, string][] = [["/", "SOC overview"], ["/events", "Live security events"], ["/detections", "Threat detection"], ["/incidents", "Incident management"],
  ["/investigations", "AI investigation center"], ["/inventory", "Firewall and site inventory"], ["/reports", "Reports"], ["/audit", "Audit trail"], ["/health", "Platform health"], ["/admin", "Administration"]];

test("signed-out visitors see only the sign-in page", async ({ page }) => {
  let checks = 0;
  page.on("request", (r) => { if (r.url().endsWith("/auth/me")) checks++; });
  await page.goto("/incidents");
  await expect(page.getByRole("link", { name: /sign in with single sign-on/i })).toBeVisible();
  await page.waitForTimeout(1500);
  expect(checks).toBeLessThanOrEqual(2);       // regression: no session-check loop while signed out
  await expect(page.getByRole("navigation")).toHaveCount(0);
});

test("an account without a role gets no data and no navigation", async ({ page }) => {
  await signIn(page, "demo-norole");
  await expect(page.getByRole("alert").filter({ hasText: "has no SOC role" })).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0);
});

test("administrator can open all ten pages without a failed request", async ({ page }) => {
  const failures: string[] = [];
  page.on("response", (r) => { if (r.status() >= 400 && !r.url().endsWith("/auth/me")) failures.push(`${r.status()} ${r.url()}`); });
  page.on("pageerror", (e) => failures.push(String(e)));
  await signIn(page, "demo-admin");
  for (const [path, title] of PAGES) {
    await page.goto(path);
    await heading(page, title);
    await page.waitForLoadState("networkidle");
  }
  expect(failures).toEqual([]);
});

test("analyst navigation hides what the role cannot use, and direct links are refused", async ({ page }) => {
  await signIn(page, "demo-analyst");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: "Incidents" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "Administration" })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "Audit trail" })).toHaveCount(0);
  await page.goto("/admin");
  await expect(page.getByText("You do not have access to this page")).toBeVisible();
});

test("auditor is read-only: sees the audit trail, gets no change controls", async ({ page }) => {
  await signIn(page, "demo-auditor");
  await page.goto("/incidents");
  await heading(page, "Incident management");
  await expect(page.getByRole("button", { name: "New incident" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Saved views" })).toHaveCount(0);
  await page.goto("/detections");
  await heading(page, "Threat detection");
  await expect(page.getByRole("table").getByText("Enabled").first()).toBeVisible();
  await expect(page.getByRole("switch")).toHaveCount(0);
  await page.goto("/audit");
  await expect(page.getByRole("table", { name: "Audit events" })).toBeVisible();
});

test("overview shows demo counts and a chart with a table view", async ({ page }) => {
  await signIn(page, "demo-lead");
  await heading(page, "SOC overview");
  await expect(page.getByText("Demo data", { exact: true })).toBeVisible();      // fixtures are labelled on every page
  await expect(page.getByText("Open incidents").first()).toBeVisible();
  const card = page.locator("section", { has: page.getByRole("heading", { name: "Event timeline" }) });
  await card.getByRole("button", { name: /table/i }).click();
  await expect(card.getByRole("table")).toBeVisible();
});

test("events: filter, open an event, read the raw log", async ({ page }) => {
  await signIn(page, "demo-analyst");
  await page.goto("/events?range=24h");
  await page.getByLabel("Category").selectOption("utm");
  await expect(page).toHaveURL(/event_type=utm/);
  const rows = page.getByRole("table", { name: /events/i }).locator("tbody tr");
  await expect(rows.first()).toContainText("utm");
  await rows.first().click();
  const drawer = page.getByRole("dialog");
  await drawer.getByRole("tab", { name: /raw/i }).click();
  await expect(drawer).toContainText("DEMO date=");
});

test("analyst creates an incident, adds a note; a lead sees it arrive without reloading", async ({ browser }) => {
  const lead = await sessionFor(browser, "demo-lead");
  await lead.page.goto("/incidents");
  await heading(lead.page, "Incident management");
  await expect(lead.page.getByText("Live", { exact: true })).toBeVisible();

  const analyst = await sessionFor(browser, "demo-analyst");
  await analyst.page.goto("/incidents");
  await analyst.page.getByRole("button", { name: "New incident" }).click();
  const title = `E2E manual incident ${Date.now()}`;
  await analyst.page.getByLabel("Title").fill(title);
  await analyst.page.getByRole("button", { name: "Create incident" }).click();
  await heading(analyst.page, title);
  // Notes need ownership: the analyst works on the incident already assigned to them.
  await analyst.page.goto("/incidents?q=INC-000001");
  await analyst.page.getByRole("table").getByText("INC-000001").click();
  await heading(analyst.page, /SSL VPN brute force from 203\.0\.113\.50/);
  await analyst.page.getByRole("tab", { name: /notes/i }).click();
  const noteText = `E2E note ${Date.now()}: checked the firewall log.`;
  await analyst.page.getByLabel("New note").fill(noteText);
  await analyst.page.getByRole("button", { name: "Add note" }).click();
  await expect(analyst.page.getByText(noteText)).toBeVisible();

  await expect(lead.page.getByText(title)).toBeVisible({ timeout: 10_000 });      // pushed over the event stream
  await lead.context.close();
  await analyst.context.close();
});

test("administrator disables a rule after confirming, and the change is in the audit trail", async ({ browser }) => {
  const lead = await sessionFor(browser, "demo-admin");
  await lead.page.goto("/detections");
  const toggle = lead.page.getByRole("switch", { name: "Malware blocked (DEMO) enabled" });
  await expect(toggle).toBeChecked();
  await toggle.click();
  await lead.page.getByRole("button", { name: "Disable rule" }).click();
  await expect(toggle).not.toBeChecked();
  await toggle.click();
  await lead.page.getByRole("button", { name: "Enable rule" }).click();
  await expect(toggle).toBeChecked();
  await lead.context.close();

  const auditor = await sessionFor(browser, "demo-auditor");
  await auditor.page.goto("/audit?resource_type=detection_rule");
  await expect(auditor.page.getByRole("table", { name: "Audit events" }).locator("tbody tr").first()).toContainText(/demo-admin@example\.test.*detection\.rule\.enable/);
  await auditor.context.close();
});

test("saved views are stored per user and restore the filters", async ({ page }) => {
  await signIn(page, "demo-analyst-2");
  await page.goto("/incidents");
  await page.getByLabel("Severity").selectOption("critical");
  await page.getByRole("button", { name: "Saved views" }).click();
  const name = `Critical ${Date.now()}`;
  await page.getByLabel("Name for the current filters").fill(name);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await page.goto("/incidents");
  await page.getByRole("button", { name: "Saved views" }).click();
  await page.getByRole("button", { name, exact: true }).click();
  await expect(page).toHaveURL(/severity=critical/);
});

test("reports: a lead requests a report, the worker produces it and it downloads", async ({ page }) => {
  await signIn(page, "demo-lead");
  await page.goto("/reports");
  await expect(page.getByText("The report worker is not running")).toHaveCount(0);
  await page.getByLabel("Report", { exact: true }).selectOption("weekly_soc");
  await page.getByLabel("Format").selectOption("csv");
  await page.getByRole("button", { name: "Generate" }).click();
  const link = page.getByRole("link", { name: "Download Weekly SOC report CSV" }).first();
  await expect(link).toBeVisible({ timeout: 30_000 });                       // produced by the real worker
  const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
  expect(download.suggestedFilename()).toMatch(/^weekly_soc_\d{8}_[0-9a-f]{8}\.csv$/);
  const stream = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const c of stream) chunks.push(c as Buffer);
  const text = Buffer.concat(chunks).toString("utf8");
  expect(text).toContain("DEMO DATA");
  expect(text).toContain("Weekly SOC report");
  expect(text).toContain("Incident resolution statistics");

  await page.getByLabel("From (optional)").fill("2026-01-01");               // one date only: refused in the form
  await expect(page.getByRole("button", { name: "Generate" })).toBeDisabled();
});

test("reports: an auditor can download but not request", async ({ page }) => {
  await signIn(page, "demo-auditor");
  await page.goto("/reports");
  await expect(page.getByRole("button", { name: "Generate" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: /^Download / }).first()).toBeVisible({ timeout: 30_000 });
  await page.goto("/audit");
  await expect(page.getByText("report.generate").first()).toBeVisible();
});

test("health: infrastructure metrics show values, thresholds and missing data honestly", async ({ page }) => {
  await signIn(page, "demo-analyst");
  await page.goto("/health");
  const table = page.getByRole("table", { name: "Infrastructure metrics by component" });
  await expect(table).toBeVisible();
  await expect(table.getByRole("row", { name: /Spool used/ })).toContainText("61.0%");
  await expect(table.getByRole("row", { name: /Spool used/ })).toContainText("Warning");
  await expect(table.getByRole("row", { name: /Data volume used/ })).toContainText("No data");
  await expect(table.getByRole("row", { name: /Cluster status red/ })).toContainText("Not configured");
  await expect(table.getByRole("row", { name: /Delivery success/ })).toContainText("OK");
  await expect(page.getByRole("heading", { name: "Report worker" }).locator("..")).toContainText("Running");
});

test("administrator assigns a role and stores a configuration entry", async ({ page }) => {
  await signIn(page, "demo-admin");
  await page.goto("/admin");
  await page.getByRole("button", { name: "Assign a role to Nobody (DEMO, no role)" }).click();
  await page.getByRole("dialog").getByRole("combobox").selectOption("auditor");
  await page.getByRole("button", { name: "Assign role" }).click();
  await expect(page.getByRole("row", { name: /Nobody \(DEMO, no role\)/ })).toContainText("Auditor");
  await page.getByRole("button", { name: "Remove role Auditor from Nobody (DEMO, no role)" }).click();
  await expect(page.getByRole("row", { name: /Nobody \(DEMO, no role\)/ })).toContainText("No role");

  await page.getByRole("tab", { name: "Application settings" }).click();
  await page.getByRole("button", { name: "New entry" }).click();
  const key = `e2e.setting_${Date.now()}`;
  await page.getByLabel("Key").fill(key);
  await page.getByLabel("Value (JSON object)").fill('{"enabled": true}');
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText(key, { exact: true })).toBeVisible();
});

test("dark mode is a choice that survives a reload", async ({ page }) => {
  await signIn(page, "demo-analyst");
  await page.getByRole("button", { name: /dark|theme/i }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});
