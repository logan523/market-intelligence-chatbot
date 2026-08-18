import { describe, it, expect, vi } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// the stakeholder 6/29 — render-level guard for the Export button. The pure-function tests
// in MessageBubble.test.ts cover isDownloadableTable; these assert the button
// actually appears in the rendered bubble (the gap that let it regress 4+
// times). ChartRenderer pulls in Chart.js (needs a real canvas), so stub it —
// we only care that a chart's PRESENCE flips Export on, not how it draws.
vi.mock("./ChartRenderer", () => ({ ChartRenderer: () => null }));
vi.mock("./api/csv", () => ({ downloadCsv: vi.fn() }));
vi.mock("./api/history", () => ({ submitMessageFeedback: vi.fn() }));

import { MessageBubble } from "./MessageBubble";

const EXPORT = 'aria-label="Export to Excel"';
const base = { id: "m1", role: "assistant" as const, status: "done" as const };

const render = (msg: Record<string, unknown>): string =>
  renderToStaticMarkup(React.createElement(MessageBubble, { message: msg as never }));

describe("MessageBubble render — Export button visibility", () => {
  it("renders Export for a CHART-ONLY aggregate (no markdown table) — the stakeholder 6/29", () => {
    const html = render({
      ...base,
      content: "Median price per acre by state — see the chart below.",
      charts: [{ type: "bar", data: {} }],
      query: { query_id: "q1", table_kind: "aggregate", expandable: false, shown: 0, total: 15 },
    });
    expect(html).toContain(EXPORT);
  });

  it("renders Export for a normal multi-row table pre-expand (ac01bae 6/19)", () => {
    const html = render({
      ...base,
      content: "| County | PPA |\n|---|---|\n| Cass | 1850 |\n| Bell | 1700 |",
      query: { query_id: "q2", table_kind: "aggregate", expandable: true, shown: 20, total: 95 },
    });
    expect(html).toContain(EXPORT);
  });

  it("renders Export for a small fully-shown table (the bug the stakeholder hit)", () => {
    const html = render({
      ...base,
      content: "| County | PPA |\n|---|---|\n| Cass | 1850 |",
      query: { query_id: "q3", table_kind: "aggregate", expandable: false, shown: 1, total: 1 },
    });
    expect(html).toContain(EXPORT);
  });

  it("does NOT render Export for a no-data response (table_kind none, no chart)", () => {
    const html = render({
      ...base,
      content: "No investment-grade data available for that area.",
      query: { query_id: "q4", table_kind: "none", expandable: false, shown: 0, total: 0 },
    });
    expect(html).not.toContain(EXPORT);
  });

  it("does NOT render Export for an assistant message with no query metadata", () => {
    const html = render({ ...base, content: "Here is some general guidance about land." });
    expect(html).not.toContain(EXPORT);
  });
});
