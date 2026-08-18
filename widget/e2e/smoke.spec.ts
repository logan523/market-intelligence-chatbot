import { test, expect } from "@playwright/test";

/**
 * Smoke: the widget mounts into its open Shadow DOM and the input is reachable.
 * If this fails, the harness (dev server / shadow-DOM piercing / launcher) is
 * broken and the behavior specs are moot — so it runs first.
 */
test("widget mounts and the message input is present", async ({ page }) => {
  await page.goto("/");
  // Some widgets start collapsed behind a launcher FAB — open it if present.
  const launcher = page.locator(".mc-launcher, .mc-fab, [class*='launch']");
  if (await launcher.first().isVisible().catch(() => false)) {
    await launcher.first().click();
  }
  // Open shadow root (mode:"open") → Playwright locators pierce it automatically.
  await expect(page.locator(".mc-input")).toBeVisible({ timeout: 15_000 });
});
