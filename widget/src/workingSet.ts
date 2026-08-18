// W2 (7/9) — the working set, derived from message metadata. Pure helpers, no
// React: the per-turn `active_filters` snapshots already live on
// messages[n].query (the metadata SSE event), so the "state" of the working
// set IS the message list — no store, no context, no divergence. History
// restore gets the bar back for free (query_metadata is persisted per turn).
import type { Message } from "./hooks/useChat";

export interface ActiveFilters {
  scope?: { state?: string | null; county?: string | null; fips?: string | null };
  window_days?: number | null;
  dom?: { op: string; value: number };
  mos?: { op: string; value: number };
  str_pct?: { op: string; value: number };
  ar_pct?: { op: string; value: number };
  density?: { op: string; value: number };
  ppa?: { min?: number | null; max?: number | null };
  acres?: { min?: number | null; max?: number | null };
}

export interface FilterChip {
  key: string;
  label: string;
}

function _money(n: number): string {
  if (n >= 1000) {
    const k = n / 1000;
    return `$${Number.isInteger(k) ? k : k.toFixed(1)}k`;
  }
  return `$${n}`;
}

function _range(min?: number | null, max?: number | null, unit = ""): string {
  if (min != null && max != null) return `${min}–${max}${unit}`;
  if (max != null) return `≤ ${max}${unit}`;
  return `≥ ${min}${unit}`;
}

function _moneyRange(min?: number | null, max?: number | null): string {
  if (min != null && max != null) return `${_money(min)}–${_money(max)}`;
  if (max != null) return `under ${_money(max)}`;
  return `over ${_money(min as number)}`;
}

/** Human chips from an active_filters payload. Single source of chip text. */
export function formatFilterChips(f: ActiveFilters | null | undefined): FilterChip[] {
  if (!f || typeof f !== "object") return [];
  const chips: FilterChip[] = [];
  const scope = f.scope;
  if (scope?.county) {
    chips.push({
      key: "scope",
      label: scope.state ? `${scope.county}, ${scope.state}` : scope.county,
    });
  } else if (scope?.state) {
    chips.push({ key: "scope", label: scope.state });
  }
  if (f.dom) chips.push({ key: "dom", label: `DOM ${f.dom.op} ${f.dom.value}` });
  if (f.mos) chips.push({ key: "mos", label: `MoS ${f.mos.op} ${f.mos.value}` });
  if (f.str_pct) chips.push({ key: "str_pct", label: `STR ${f.str_pct.op} ${f.str_pct.value}%` });
  if (f.ar_pct) chips.push({ key: "ar_pct", label: `AR ${f.ar_pct.op} ${f.ar_pct.value}%` });
  if (f.density)
    chips.push({ key: "density", label: `Density ${f.density.op} ${f.density.value}/sq mi` });
  if (f.ppa && (f.ppa.min != null || f.ppa.max != null))
    chips.push({ key: "ppa", label: `${_moneyRange(f.ppa.min, f.ppa.max)}/ac` });
  if (f.acres && (f.acres.min != null || f.acres.max != null))
    chips.push({ key: "acres", label: `${_range(f.acres.min, f.acres.max, " ac")}` });
  if (typeof f.window_days === "number" && f.window_days > 0) {
    const months = Math.round(f.window_days / 30);
    chips.push({
      key: "window",
      label: months >= 2 ? `Last ${months} mo` : `Last ${f.window_days} days`,
    });
  }
  return chips;
}

function _hasContent(f: ActiveFilters | null | undefined): boolean {
  return formatFilterChips(f).length > 0;
}

/** The latest COMPLETED assistant turn's active_filters (streaming turns are
 * excluded so the bar never flickers mid-answer). */
export function latestActiveFilters(messages: Message[]): ActiveFilters | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role !== "assistant") continue;
    if (m.status !== "done") continue;
    const af = (m.query as { active_filters?: ActiveFilters } | undefined)?.active_filters;
    if (_hasContent(af)) return af as ActiveFilters;
  }
  return null;
}

/** Walk back to the previous DISTINCT filter set (for Undo). */
export function previousActiveFilters(messages: Message[]): ActiveFilters | null {
  const current = latestActiveFilters(messages);
  if (!current) return null;
  const currentKey = JSON.stringify(formatFilterChips(current));
  let passedCurrent = false;
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role !== "assistant" || m.status !== "done") continue;
    const af = (m.query as { active_filters?: ActiveFilters } | undefined)?.active_filters;
    if (!_hasContent(af)) continue;
    if (!passedCurrent) {
      if (JSON.stringify(formatFilterChips(af)) === currentKey) passedCurrent = true;
      continue;
    }
    if (JSON.stringify(formatFilterChips(af)) !== currentKey) return af as ActiveFilters;
  }
  return null;
}

/** W3 Undo — convert the DISPLAY shape (active_filters: {op,value}/{min,max})
 * back to the CLASSIFIER shape the backend's refine.set expects
 * ({operator,value} thresholds; ppa/acreage {min,max}). Scope and window are
 * deliberately NOT restored — Undo restores THRESHOLDS; scope rides the
 * conversation. */
export function activeFiltersToMarketFilters(
  f: ActiveFilters | null | undefined
): Record<string, unknown> {
  if (!f || typeof f !== "object") return {};
  const out: Record<string, unknown> = {};
  for (const key of ["dom", "mos", "str_pct", "ar_pct"] as const) {
    const v = f[key];
    if (v && typeof v.op === "string" && typeof v.value === "number") {
      out[key] = { operator: v.op, value: v.value };
    }
  }
  if (f.ppa && (f.ppa.min != null || f.ppa.max != null)) {
    out.ppa = {
      ...(f.ppa.min != null ? { min: f.ppa.min } : {}),
      ...(f.ppa.max != null ? { max: f.ppa.max } : {}),
    };
  }
  if (f.acres && (f.acres.min != null || f.acres.max != null)) {
    out.acreage = {
      ...(f.acres.min != null ? { min: f.acres.min } : {}),
      ...(f.acres.max != null ? { max: f.acres.max } : {}),
    };
  }
  return out;
}

/** Clean a table-cell's text into an entity name for drill-down: strips rank
 * prefixes ("1. "), medals, bold remnants, ", ST" suffixes stay intact. */
export function extractRowEntity(cellText: string | null | undefined): string | null {
  if (!cellText) return null;
  const cleaned = cellText
    .replace(/[🥇🥈🥉📍⭐️✨]/gu, "")
    .replace(/^\s*\d+[.)]\s*/, "")
    .replace(/\*\*/g, "")
    .trim();
  return cleaned || null;
}
