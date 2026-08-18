import { describe, it, expect } from "vitest";
import {
  formatFilterChips,
  latestActiveFilters,
  previousActiveFilters,
  extractRowEntity,
  type ActiveFilters,
} from "./workingSet";
import type { Message } from "./hooks/useChat";

// W2 (7/9) — pure working-set helpers: chip text (single source), derivation
// from the message list, Undo walkback, drill-row entity cleaning.

const _af = (over: Partial<ActiveFilters> = {}): ActiveFilters => ({
  scope: { state: "TN", county: null, fips: null },
  window_days: 180,
  ...over,
});

function msg(over: Partial<Message>): Message {
  return { id: Math.random().toString(36).slice(2), role: "assistant",
    content: "x", status: "done", ...over } as Message;
}

function withAf(af: ActiveFilters | undefined, over: Partial<Message> = {}): Message {
  return msg({
    query: {
      query_id: "q", expandable: false, shown: 0, total: null,
      table_kind: "aggregate", active_filters: af as Record<string, unknown>,
    },
    ...over,
  });
}

describe("formatFilterChips", () => {
  it("formats each filter kind", () => {
    const chips = formatFilterChips({
      scope: { state: "TN", county: "Anderson", fips: "47001" },
      window_days: 180,
      dom: { op: "<", value: 90 },
      str_pct: { op: ">", value: 40 },
      ppa: { min: null, max: 3000 },
      acres: { min: 5, max: 15 },
    });
    const labels = chips.map((c) => c.label);
    expect(labels).toContain("Anderson, TN");
    expect(labels).toContain("DOM < 90");
    expect(labels).toContain("STR > 40%");
    expect(labels).toContain("under $3k/ac");
    expect(labels).toContain("5–15 ac");
    expect(labels).toContain("Last 6 mo");
  });

  it("state-only scope + min-only ranges", () => {
    const labels = formatFilterChips({
      scope: { state: "TX", county: null, fips: null },
      ppa: { min: 1000, max: null },
    }).map((c) => c.label);
    expect(labels).toContain("TX");
    expect(labels).toContain("over $1k/ac");
  });

  it("empty/null/unknown-keys → no chips (version skew)", () => {
    expect(formatFilterChips(null)).toEqual([]);
    expect(formatFilterChips(undefined)).toEqual([]);
    expect(formatFilterChips({} as ActiveFilters)).toEqual([]);
    expect(
      formatFilterChips({ scope: { state: null, county: null, fips: null },
        window_days: null, future_key: 1 } as unknown as ActiveFilters)
    ).toEqual([]);
  });
});

describe("latestActiveFilters", () => {
  it("picks the last DONE assistant turn with content", () => {
    const a = _af({ dom: { op: "<", value: 120 } });
    const b = _af({ dom: { op: "<", value: 60 } });
    const messages = [withAf(a), msg({ role: "user", content: "next" }), withAf(b)];
    expect(latestActiveFilters(messages)?.dom?.value).toBe(60);
  });

  it("skips streaming and error turns (no mid-stream flicker)", () => {
    const done = _af({ dom: { op: "<", value: 120 } });
    const streaming = _af({ dom: { op: "<", value: 30 } });
    const messages = [
      withAf(done),
      withAf(streaming, { status: "streaming" }),
      msg({ status: "error", content: "boom" }),
    ];
    expect(latestActiveFilters(messages)?.dom?.value).toBe(120);
  });

  it("skips turns without the field (pre-W2 history rows)", () => {
    const messages = [withAf(undefined), withAf(_af({ mos: { op: "<", value: 6 } }))];
    expect(latestActiveFilters(messages)?.mos?.value).toBe(6);
  });

  it("null when no turn has content", () => {
    expect(latestActiveFilters([msg({}), msg({ role: "user" })])).toBeNull();
  });
});

describe("previousActiveFilters (Undo walkback)", () => {
  it("finds the previous DISTINCT set", () => {
    const first = _af({ dom: { op: "<", value: 120 } });
    const second = _af({ dom: { op: "<", value: 60 } });
    const messages = [withAf(first), withAf(second)];
    expect(previousActiveFilters(messages)?.dom?.value).toBe(120);
  });

  it("skips consecutive IDENTICAL sets", () => {
    const first = _af({ dom: { op: "<", value: 120 } });
    const same = _af({ dom: { op: "<", value: 60 } });
    const messages = [withAf(first), withAf(same), withAf({ ...same })];
    expect(previousActiveFilters(messages)?.dom?.value).toBe(120);
  });

  it("null when there is no distinct predecessor", () => {
    expect(previousActiveFilters([withAf(_af())])).toBeNull();
  });
});

describe("extractRowEntity", () => {
  it.each([
    ["1. Fentress", "Fentress"],
    ["12) Marion, FL", "Marion, FL"],
    ["🥇 Loving, TX", "Loving, TX"],
    ["**Anderson**", "Anderson"],
    ["  Knox  ", "Knox"],
  ])("%s → %s", (raw, want) => {
    expect(extractRowEntity(raw)).toBe(want);
  });

  it("empty/null → null", () => {
    expect(extractRowEntity("")).toBeNull();
    expect(extractRowEntity(null)).toBeNull();
    expect(extractRowEntity("  ")).toBeNull();
  });
});
