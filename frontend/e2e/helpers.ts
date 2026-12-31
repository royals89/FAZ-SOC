import { expect, type Browser, type Page } from "@playwright/test";

export type Persona = "demo-analyst" | "demo-analyst-2" | "demo-lead" | "demo-admin" | "demo-auditor" | "demo-norole";

/** Sign in through the DEV-ONLY identity provider by picking a demo persona. */
export async function signIn(page: Page, persona: Persona) {
  await page.goto("/");
  await page.getByRole("link", { name: /sign in/i }).click();
  await page.locator(`a[data-persona="${persona}"]`).click();
  await page.waitForURL((u) => u.port !== "9400");      // back from the identity provider
}

export async function sessionFor(browser: Browser, persona: Persona) {
  const context = await browser.newContext();
  const page = await context.newPage();
  await signIn(page, persona);
  return { context, page };
}

export const heading = (page: Page, name: string | RegExp) => expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
