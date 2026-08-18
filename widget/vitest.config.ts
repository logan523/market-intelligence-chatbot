import { defineConfig } from "vitest/config";

// Phase B.1 (QF4) — standalone vitest config so the production vite.config.ts
// (the IIFE library build) stays untouched.
// WS5 (6/30) — jsdom + .test.tsx so React component/effect tests are possible
// (the scroll-pin effect, history adoption, chart-renderer wiring — none of
// which were testable under the old 'node' env). The existing pure string→
// string tests (*.test.ts) and the renderToStaticMarkup render test still run.
export default defineConfig({
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
    setupFiles: ["./vitest.setup.ts"],
  },
});
