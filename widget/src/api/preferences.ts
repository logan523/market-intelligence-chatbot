import { authInit, getBackendUrl } from "./_auth";

// Phase 7D: now attaches `Authorization: Bearer <jwt>` when the WP plugin
// emits one via `window.MarketChatbot.jwt`.
function fetchOpts(extraHeaders: Record<string, string> = {}): RequestInit {
  return authInit(extraHeaders);
}

export interface Preferences {
  focus_states: string[];
  default_property_type: string | null;
  budget_min: number | null;
  budget_max: number | null;
  // Phase 7B (Apr 21 2026): acreage range target per the stakeholder's 4.20 pt 2 feedback.
  // Fractional allowed (0.25, 2.5, 100). Backend validates ≥0 and swaps if
  // min > max on save.
  acreage_min: number | null;
  acreage_max: number | null;
  investment_style: string | null;
  default_time_period: string | null;
}

export const EMPTY_PREFERENCES: Preferences = {
  focus_states: [],
  default_property_type: null,
  budget_min: null,
  budget_max: null,
  acreage_min: null,
  acreage_max: null,
  investment_style: null,
  default_time_period: null,
};

// Phase 13.5.3 (5/4) — discriminated union so the widget can tell the
// difference between "user has no prefs saved" (status=empty) and "API
// call failed for some reason" (status=error). Pre-13.5.3 `fetchPreferences`
// returned EMPTY_PREFERENCES on error which was indistinguishable from
// "user truly has no prefs", causing the nudge popup to re-fire on every
// API hiccup even after the user had saved prefs (the stakeholder's recurring
// "Set up your defaults keeps showing" complaint).
export type PreferencesResult =
  | { status: "loaded"; data: Preferences }
  | { status: "empty"; data: Preferences }
  | { status: "error"; error: string; data: Preferences };

export async function fetchPreferencesWithStatus(): Promise<PreferencesResult> {
  try {
    const res = await fetch(`${getBackendUrl()}/history/preferences`, fetchOpts());
    if (!res.ok) {
      return {
        status: "error",
        error: `HTTP ${res.status}`,
        data: { ...EMPTY_PREFERENCES },
      };
    }
    const data = await res.json();
    const prefs = data?.preferences ?? {};
    const parsed: Preferences = {
      focus_states: Array.isArray(prefs.focus_states) ? prefs.focus_states : [],
      default_property_type: prefs.default_property_type ?? null,
      budget_min: typeof prefs.budget_min === "number" ? prefs.budget_min : null,
      budget_max: typeof prefs.budget_max === "number" ? prefs.budget_max : null,
      acreage_min: typeof prefs.acreage_min === "number" ? prefs.acreage_min : null,
      acreage_max: typeof prefs.acreage_max === "number" ? prefs.acreage_max : null,
      investment_style: prefs.investment_style ?? null,
      default_time_period: prefs.default_time_period ?? null,
    };
    return preferencesAreEmpty(parsed)
      ? { status: "empty", data: parsed }
      : { status: "loaded", data: parsed };
  } catch (e) {
    return {
      status: "error",
      error: e instanceof Error ? e.message : String(e),
      data: { ...EMPTY_PREFERENCES },
    };
  }
}

// Back-compat shim: existing callers that only need the prefs data.
// New code should call fetchPreferencesWithStatus and check status.
export async function fetchPreferences(): Promise<Preferences> {
  const result = await fetchPreferencesWithStatus();
  return result.data;
}

export async function savePreferences(prefs: Preferences): Promise<boolean> {
  try {
    const res = await fetch(`${getBackendUrl()}/history/preferences`, {
      method: "PUT",
      ...fetchOpts({ "Content-Type": "application/json" }),
      body: JSON.stringify({ preferences: prefs }),
    });
    return res.ok;
  } catch {
    return false;
  }
}

export async function deletePreferences(): Promise<boolean> {
  try {
    const res = await fetch(`${getBackendUrl()}/history/preferences`, {
      method: "DELETE",
      ...fetchOpts(),
    });
    return res.ok;
  } catch {
    return false;
  }
}

export function preferencesAreEmpty(prefs: Preferences): boolean {
  return (
    prefs.focus_states.length === 0 &&
    !prefs.default_property_type &&
    prefs.budget_min === null &&
    prefs.budget_max === null &&
    prefs.acreage_min === null &&
    prefs.acreage_max === null &&
    !prefs.investment_style &&
    !prefs.default_time_period
  );
}
