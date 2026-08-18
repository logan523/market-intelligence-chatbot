import React from "react";
import type { Preferences } from "./api/preferences";

// Phase 9.10 (5/1 — the maintainer "AR + IL but template said Georgia") — render
// templates that respect the FULL focus_states array, not just the first
// element. Pre-fix this only consumed `focus_states[0]`, dropping the
// second/third state silently, AND fell back to hardcoded "Georgia" /
// "Florida" / "Texas" when no preference was set. Those were vestigial
// demo defaults that should never have shipped — they confused any user
// without prefs into thinking the bot is GA/FL/TX-only.
//
// New behavior:
//   - 0 states (empty/undefined): state-agnostic queries (national scope).
//   - 1 state: same as before — single state name interpolated.
//   - 2+ states: natural-English multi-state list ("AR and IL",
//     "AR, IL, and TN" with Oxford comma).
//
// Sonnet's classifier already handles "AR or IL" / "AR and IL" patterns —
// verified historically in Phase 7P.
export interface ExplorerAction {
  icon: string;
  title: string;
  desc: string;
  query: string;
  // WS3-L2 (7/9): the chip's known intent — lets the backend skip the Haiku
  // classify round-trip for the market chips (answerable).
  intent: string;
  // Phase (6/3, the stakeholder): when true, clicking the chip PREFILLS the composer with
  // `query` and focuses it instead of sending immediately — for inquiries that
  // need the user to add an identifier, e.g. "Comp a parcel: <APN>".
  prefill?: boolean;
}

// the stakeholder 6/29 — every entry chip now PREFILLS the composer with a follow-up starter
// (like "Comp a parcel"), instead of firing a canned, state-guessed query. The
// follow-up IS the ask ("what markets do you want to compare?"). "Find
// Opportunities" was removed — it overlapped "Market Snapshot". `preferences` is
// kept on the signature for call-site stability but no longer auto-fills chips.
export function buildActions(_preferences?: Preferences | null): ExplorerAction[] {
  return [
    {
      // Phase (6/3, the stakeholder): comping is the headline — pinned first. Prefill so the
      // user adds the APN/address before sending (the bare query also clarifies
      // gracefully, but prefill avoids the extra round-trip).
      icon: "🏘️",
      title: "Comp a parcel",
      desc: "Recent sold comps and a fair market value for any parcel",
      query: "Comp a parcel: ",
      intent: "comp_search",
      prefill: true,
    },
    {
      icon: "📊",
      title: "Market Snapshot",
      desc: "Avg price, DOM, and activity — for a county, zip, or state",
      query: "Market snapshot for: ",
      intent: "answerable",
      prefill: true,
    },
    {
      icon: "📈",
      title: "Compare Markets",
      desc: "Side-by-side metrics — tell it which markets to compare",
      query: "Compare markets: ",
      intent: "answerable",
      prefill: true,
    },
    {
      // Phase 2.4 (6/3, the stakeholder): realtor lookup is national now (51 states), so
      // this no longer dead-ends. Prefill so the user adds a county before
      // sending (same pattern as the Comp chip).
      icon: "🤝",
      title: "Find a land realtor",
      desc: "Top land agents in any county, ranked by sales",
      query: "find the best land realtor in ",
      intent: "realtor_search",
      prefill: true,
    },
  ];
}

interface Props {
  onSelect: (query: string) => void;
  // Phase (6/3): prefill the composer instead of sending (for prefill chips).
  // Optional — falls back to onSelect when not provided.
  onPrefill?: (query: string, intent: string) => void;
  disabled: boolean;
  preferences?: Preferences | null;
}

export const WelcomeExplorer: React.FC<Props> = ({ onSelect, onPrefill, disabled, preferences }) => {
  const actions = buildActions(preferences);
  return (
    <div className="mc-explorer-welcome">
      <div className="mc-explorer-header">
        <span className="mc-explorer-title">What do you want to explore?</span>
      </div>
      <div className="mc-explorer-actions">
        {actions.map((a) => (
          <button
            key={a.title}
            className="mc-explorer-action"
            onClick={() => (a.prefill && onPrefill ? onPrefill(a.query, a.intent) : onSelect(a.query))}
            disabled={disabled}
          >
            <span className="mc-explorer-icon">{a.icon}</span>
            <div className="mc-explorer-text">
              <span className="mc-explorer-action-title">{a.title}</span>
              <span className="mc-explorer-action-desc">{a.desc}</span>
            </div>
            <svg className="mc-explorer-chevron" viewBox="0 0 24 24"><polyline points="9 18 15 12 9 6" /></svg>
          </button>
        ))}
      </div>
      <span className="mc-explorer-hint">or type your own question below</span>
    </div>
  );
};
