import { defineConfig, devices } from "@playwright/test";

/**
 * WS4 (7/6) — real-browser E2E for the three frontend items the stakeholder 6/29 flagged
 * (chat history, follow-ups, scroll-while-generating). These can't have a
 * backend oracle/Haiku gate, so this is their regression gate. The backend is
 * MOCKED via page.route (see e2e/mocks.ts) — no live ES/Anthropic, fully
 * deterministic. Chromium is already cached under ~/Library/Caches/ms-playwright.
 */
export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: {
    baseURL: "http://localhost:5173",
    trace: "on-first-retry",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: "./node_modules/.bin/vite --port 5173 --strictPort",
    url: "http://localhost:5173",
    reuseExistingServer: true,
    timeout: 60_000,
  },
});
