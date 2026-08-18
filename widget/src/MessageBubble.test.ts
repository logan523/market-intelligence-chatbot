import { describe, it, expect } from "vitest";
import { markdownToHtml, isDownloadableTable, isSavableResult } from "./MessageBubble";

// Phase B.1 QF4 — the property-report path used to emit "---" section dividers
// and pipe-less table separators that leaked into the widget as literal dashes
// (a bare "---" fell through to <p>---</p>). These guard the renderer fixes
// without regressing real tables, hyphenated words, or bullet lists.
describe("markdownToHtml — QF4 horizontal rules & separators", () => {
  it("renders a bare --- as <hr>, not literal dashes", () => {
    const html = markdownToHtml("Section A\n\n---\n\nSection B");
    expect(html).toContain("<hr");
    expect(html).not.toContain("<p>---</p>");
  });

  it("renders *** and ___ as <hr> too", () => {
    expect(markdownToHtml("***")).toContain("<hr");
    expect(markdownToHtml("___")).toContain("<hr");
  });

  it("renders a pipe table as a <table>", () => {
    const html = markdownToHtml(
      "| Risk Factor | Level |\n|---|---|\n| Wetlands | 0.0% (LOW) |"
    );
    expect(html).toContain("<table");
    expect(html).toContain("Risk Factor");
    expect(html).toContain("Wetlands");
  });

  it("skips a pipe-less GFM separator (---|---) instead of leaking dashes", () => {
    const html = markdownToHtml("| A | B |\n---|---\n| 1 | 2 |");
    expect(html).toContain("<table");
    expect(html).not.toContain("---|---");
  });

  it("does NOT treat a hyphenated word or a bullet as a rule", () => {
    const para = markdownToHtml("a well-priced parcel");
    expect(para).toContain("well-priced");
    expect(para).not.toContain("<hr");

    const bullet = markdownToHtml("- item one");
    expect(bullet).toContain("<li>");
    expect(bullet).not.toContain("<hr");
  });
});

// the stakeholder 6/19 — the Export/download button must render on EVERY table, not only
// truncated ones. Root cause was the widget gating Export on `expandable`
// (= total > shown), so fully-shown tables had no button. isDownloadableTable
// decouples Export from truncation.
describe("isDownloadableTable — Export on ALL tables (the stakeholder 6/19)", () => {
  const q = (over: Record<string, unknown> = {}) => ({
    query_id: "abc123",
    table_kind: "aggregate",
    expandable: false,
    shown: 8,
    total: 8,
    ...over,
  });

  it("shows Export for a small, fully-shown table (the bug the stakeholder hit)", () => {
    // expandable:false (total<=shown) but it is still a real, exportable table.
    expect(isDownloadableTable(q(), true)).toBe(true);
  });

  it("shows Export for a truncated table too", () => {
    expect(
      isDownloadableTable(q({ expandable: true, shown: 20, total: 50 }), true)
    ).toBe(true);
  });

  it("shows Export for every real table_kind", () => {
    for (const k of [
      "property",
      "aggregate",
      "cross_index",
      "zip_aggregate",
      "comp",
    ]) {
      expect(isDownloadableTable(q({ table_kind: k }), true)).toBe(true);
    }
  });

  it("hides Export when no table was rendered", () => {
    expect(isDownloadableTable(q(), false)).toBe(false);
  });

  it("hides Export for non-table responses (table_kind 'none')", () => {
    expect(isDownloadableTable(q({ table_kind: "none" }), true)).toBe(false);
  });

  it("hides Export when there is no query_id (CSV cannot be fetched)", () => {
    expect(isDownloadableTable({ table_kind: "aggregate" }, true)).toBe(false);
  });

  it("hides Export when query metadata is absent (user/error messages)", () => {
    expect(isDownloadableTable(undefined, true)).toBe(false);
  });

  // WS-B (7/29) — the server no longer ships a PREDICTED row count. When the
  // turn has no countable table (the truth set pruned every county, or a
  // single-county query rendered its own city/zip table we cannot count), it
  // now emits shown:0 / total:null / table_kind:"none" instead of leaving a
  // stale guess like shown:20 / total:3119 above a "no matches" answer.
  //
  // Pin what that shape does to the buttons. Export keys off table_kind and
  // hasRenderedTable, NOT off `shown` — so this is the deciding field.
  it("hides Export on the honest-empty shape the server now emits", () => {
    expect(
      isDownloadableTable(
        { query_id: "abc123", table_kind: "none", expandable: false, shown: 0, total: null },
        false,
      ),
    ).toBe(false);
  });

  it("still shows Export when shown is 0 but a real table_kind rendered", () => {
    // Guards against anyone "simplifying" the gate to key off `shown`: a
    // chart-only aggregate legitimately has zero markdown rows and must keep
    // its Export button (the stakeholder 6/29).
    expect(
      isDownloadableTable(
        { query_id: "abc123", table_kind: "aggregate", expandable: false, shown: 0, total: null },
        false,
        true, // hasChart
      ),
    ).toBe(true);
  });
});

// the stakeholder 6/29 — Export must ALSO appear when a chart rendered but NO markdown table
// did. Trend / by-state / by-month / single-entity aggregates answer with prose
// + a chart and zero pipe-lines, so hasRenderedTable is false and Export was
// hidden — even though the aggregate is cached and /chat/csv/{query_id} returns
// a full xlsx. Live probe 6/29 reproduced this in 5 of 8 common queries.
// isDownloadableTable now lets a chart satisfy "is there something to export",
// while table_kind !== "none" still gates out true no-data / denial responses.
describe("isDownloadableTable — chart-only aggregates (the stakeholder 6/29)", () => {
  const q = (over: Record<string, unknown> = {}) => ({
    query_id: "abc123",
    table_kind: "aggregate",
    expandable: false,
    shown: 0,
    total: 15,
    ...over,
  });

  it("shows Export when a chart rendered but no table did (the 6/29 bug)", () => {
    // hasRenderedTable=false, hasChart=true → the data is in cache behind the chart.
    expect(isDownloadableTable(q(), false, true)).toBe(true);
  });

  it("shows Export when both a table AND a chart rendered", () => {
    expect(isDownloadableTable(q(), true, true)).toBe(true);
  });

  it("hides Export for a chart with no real table_kind (denial/no-data + chart)", () => {
    expect(isDownloadableTable(q({ table_kind: "none" }), false, true)).toBe(false);
  });

  it("hides Export for a chart with no query_id (CSV cannot be fetched)", () => {
    expect(isDownloadableTable({ table_kind: "aggregate" }, false, true)).toBe(false);
  });

  it("backward-compatible: omitting hasChart defaults to false (no regression)", () => {
    // Every existing 2-arg call site behaves exactly as before.
    expect(isDownloadableTable(q(), false)).toBe(false);
  });
});

// Phase B (7/10) — the Save gate. A savable answer is a COMPLETE turn with a
// chart or table (a query_id to re-run). Mirrors isDownloadableTable + a
// done-status requirement (never offer Save on a streaming/error turn).
describe("isSavableResult — Save a chart/table (Phase B)", () => {
  const done = (over: Record<string, unknown> = {}) => ({
    status: "done" as const,
    query: { query_id: "abc123", table_kind: "aggregate", ...over },
  });

  it("savable when a completed turn rendered a table", () => {
    expect(isSavableResult(done(), true, false)).toBe(true);
  });

  it("savable when a completed turn rendered only a chart", () => {
    expect(isSavableResult(done(), false, true)).toBe(true);
  });

  it("savable for comp tables (broader than the old pin gate)", () => {
    expect(isSavableResult(done({ table_kind: "comp" }), true, false)).toBe(true);
  });

  it("NOT savable while the turn is still streaming", () => {
    expect(isSavableResult({ status: "streaming", query: { query_id: "x", table_kind: "aggregate" } }, true, false)).toBe(false);
  });

  it("NOT savable when there is neither a table nor a chart", () => {
    expect(isSavableResult(done(), false, false)).toBe(false);
  });

  it("NOT savable for no-data / denial answers (table_kind none)", () => {
    expect(isSavableResult(done({ table_kind: "none" }), true, true)).toBe(false);
  });

  it("NOT savable without a query_id (nothing to re-run)", () => {
    expect(isSavableResult({ status: "done", query: { table_kind: "aggregate" } }, true, true)).toBe(false);
  });
});
