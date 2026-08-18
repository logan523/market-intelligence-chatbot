import React, { useState, useEffect } from "react";
import { usePreferences } from "./hooks/usePreferences";
import type { Preferences } from "./api/preferences";

interface Props {
  onClose: () => void;
  /** Phase 23.5 — drag handle. ChatPanel passes its useDraggable
   *  onPointerDown so the prefs modal header can re-position the
   *  underlying panel while prefs is open (the .mc-panel-header
   *  is covered by the prefs overlay). */
  dragHandlePointerDown?: (e: React.PointerEvent) => void;
}

// 50-state list (most relevant for US land investing)
const US_STATES = [
  "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
  "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
  "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
  "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
  "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
];

// Phase 7B (Apr 21 2026): simplified per the stakeholder's 4.20 pt 2 feedback.
// "Land" and "Lots" were redundant — user-facing labels now show only
// "Vacant land" (→ ES value "Land", still the default) and "Houses"
// (→ ES value "House"). Backend _VALID_PROPERTY_TYPES keeps the full
// 10-value enum for defensive back-compat with legacy stored preferences.
const PROPERTY_TYPES = [
  { value: "Land", label: "Vacant land (default)" },
  { value: "House", label: "Houses" },
];

const INVESTMENT_STYLES = [
  { value: "flipping", label: "Flipping — buy low, resell fast" },
  { value: "buy-and-hold", label: "Buy-and-hold — long-term appreciation" },
  { value: "development", label: "Development — subdivide or improve" },
  { value: "recreational", label: "Recreational — personal use" },
];

// Phase 7B (Apr 21 2026): expanded time period options per the stakeholder's PDF +
// audio feedback. Legacy "last_year" still accepted by backend and
// rendered same as "last_12m"; UI now exposes finer granularity.
const TIME_PERIODS = [
  { value: "last_30d", label: "Last 30 days" },
  { value: "last_90d", label: "Last 90 days" },
  { value: "last_6m", label: "Last 6 months" },
  { value: "last_12m", label: "Last 12 months" },
  { value: "last_24m", label: "Last 24 months" },
  { value: "last_36m", label: "Last 36 months" },
  { value: "last_5y", label: "Last 5 years" },
  { value: "all_time", label: "All time" },
];


export const PreferencesModal: React.FC<Props> = ({ onClose, dragHandlePointerDown }) => {
  const { preferences, loaded, saving, save, clear } = usePreferences();
  const [draft, setDraft] = useState<Preferences>(preferences);
  const [savedBanner, setSavedBanner] = useState(false);

  useEffect(() => {
    setDraft(preferences);
  }, [preferences]);

  const toggleState = (code: string) => {
    setDraft((d) => {
      const has = d.focus_states.includes(code);
      const next = has
        ? d.focus_states.filter((s) => s !== code)
        : [...d.focus_states, code].slice(0, 15);
      return { ...d, focus_states: next };
    });
  };

  const handleSave = async () => {
    const ok = await save(draft);
    if (ok) {
      setSavedBanner(true);
      setTimeout(() => setSavedBanner(false), 1500);
    }
  };

  const handleClear = async () => {
    if (!confirm("Clear all saved preferences?")) return;
    await clear();
  };

  const budgetLabel = (v: number | null): string =>
    v === null ? "" : `$${v.toLocaleString()}`;

  return (
    <div className="mc-prefs-overlay" onClick={onClose}>
      <div className="mc-prefs-modal" onClick={(e) => e.stopPropagation()}>
        <div className="mc-prefs-header" onPointerDown={dragHandlePointerDown}>
          <div className="mc-prefs-title">Preferences</div>
          <button className="mc-prefs-close" onClick={onClose} aria-label="Close">×</button>
        </div>

        <div className="mc-prefs-subtitle">
          Set defaults once so you don't have to repeat yourself every time.
        </div>

        {!loaded && <div className="mc-prefs-loading">Loading...</div>}

        {loaded && (
          <div className="mc-prefs-body">
            {/* Focus states */}
            <div className="mc-prefs-section">
              <div className="mc-prefs-section-title">
                Focus states
                {draft.focus_states.length > 0 && (
                  <span className="mc-prefs-count"> ({draft.focus_states.length})</span>
                )}
              </div>
              <div className="mc-prefs-section-hint">
                Click to toggle. Up to 15 states.
              </div>
              <div className="mc-prefs-state-grid">
                {US_STATES.map((code) => (
                  <button
                    key={code}
                    type="button"
                    className={`mc-prefs-state-chip ${
                      draft.focus_states.includes(code) ? "mc-prefs-state-chip--active" : ""
                    }`}
                    onClick={() => toggleState(code)}
                  >
                    {code}
                  </button>
                ))}
              </div>
            </div>

            {/* Property type */}
            <div className="mc-prefs-section">
              <div className="mc-prefs-section-title">Default property type</div>
              <select
                className="mc-prefs-select"
                value={draft.default_property_type ?? ""}
                onChange={(e) =>
                  setDraft({ ...draft, default_property_type: e.target.value || null })
                }
              >
                <option value="">— no default —</option>
                {PROPERTY_TYPES.map((pt) => (
                  <option key={pt.value} value={pt.value}>
                    {pt.label}
                  </option>
                ))}
              </select>
            </div>

            {/* Budget */}
            <div className="mc-prefs-section">
              <div className="mc-prefs-section-title">Budget range</div>
              <div className="mc-prefs-budget-row">
                <input
                  className="mc-prefs-budget-input"
                  type="number"
                  min={0}
                  step={1000}
                  placeholder="min"
                  value={draft.budget_min ?? ""}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      budget_min: e.target.value ? parseInt(e.target.value) : null,
                    })
                  }
                />
                <span className="mc-prefs-budget-to">to</span>
                <input
                  className="mc-prefs-budget-input"
                  type="number"
                  min={0}
                  step={1000}
                  placeholder="max"
                  value={draft.budget_max ?? ""}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      budget_max: e.target.value ? parseInt(e.target.value) : null,
                    })
                  }
                />
              </div>
              {(draft.budget_min !== null || draft.budget_max !== null) && (
                <div className="mc-prefs-section-hint">
                  {budgetLabel(draft.budget_min) || "any"} to{" "}
                  {budgetLabel(draft.budget_max) || "any"}
                  {/* Phase 45d (5/21, a reviewer): mirror the acreage swap hint
                      so reversed budget min/max signals are surfaced to the
                      user. Backend swaps on save via PreferencesFields. */}
                  {draft.budget_min !== null &&
                    draft.budget_max !== null &&
                    draft.budget_min > draft.budget_max && (
                      <span className="mc-prefs-swap-note">
                        {" "}— min and max will be swapped on save
                      </span>
                    )}
                </div>
              )}
            </div>

            {/* Phase 7B: Acreage range target — the stakeholder 4.20 pt 2 */}
            <div className="mc-prefs-section">
              <div className="mc-prefs-section-title">Acreage range target</div>
              <div className="mc-prefs-section-hint">
                The typical parcel size you look at. Fractional OK (e.g., 0.25).
              </div>
              <div className="mc-prefs-budget-row">
                <input
                  className="mc-prefs-budget-input"
                  type="number"
                  min={0}
                  step={0.25}
                  placeholder="min"
                  value={draft.acreage_min ?? ""}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      acreage_min: e.target.value ? parseFloat(e.target.value) : null,
                    })
                  }
                />
                <span className="mc-prefs-budget-to">to</span>
                <input
                  className="mc-prefs-budget-input"
                  type="number"
                  min={0}
                  step={0.25}
                  placeholder="max"
                  value={draft.acreage_max ?? ""}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      acreage_max: e.target.value ? parseFloat(e.target.value) : null,
                    })
                  }
                />
                <span className="mc-prefs-budget-to">acres</span>
              </div>
              {(draft.acreage_min !== null || draft.acreage_max !== null) && (
                <div className="mc-prefs-section-hint">
                  {draft.acreage_min ?? "any"} to {draft.acreage_max ?? "any"} acres
                  {/* Phase 7C (Apr 23 2026) per a reviewer's PR #7 non-blocker:
                      close the loop with a hint when inputs are inverted. The
                      server silently swaps on save, but the user shouldn't be
                      surprised by what they see rendered after saving. */}
                  {draft.acreage_min !== null &&
                    draft.acreage_max !== null &&
                    draft.acreage_min > draft.acreage_max && (
                      <span className="mc-prefs-swap-note">
                        {" "}— min and max will be swapped on save
                      </span>
                    )}
                </div>
              )}
            </div>

            {/* Investment style */}
            <div className="mc-prefs-section">
              <div className="mc-prefs-section-title">Investment style</div>
              <div className="mc-prefs-radio-group">
                {INVESTMENT_STYLES.map((s) => (
                  <label key={s.value} className="mc-prefs-radio-label">
                    <input
                      type="radio"
                      name="investment_style"
                      value={s.value}
                      checked={draft.investment_style === s.value}
                      onChange={() => setDraft({ ...draft, investment_style: s.value })}
                    />
                    <span>{s.label}</span>
                  </label>
                ))}
                <label className="mc-prefs-radio-label">
                  <input
                    type="radio"
                    name="investment_style"
                    value=""
                    checked={!draft.investment_style}
                    onChange={() => setDraft({ ...draft, investment_style: null })}
                  />
                  <span>No preference</span>
                </label>
              </div>
            </div>

            {/* Time period */}
            <div className="mc-prefs-section">
              <div className="mc-prefs-section-title">Default time period</div>
              <select
                className="mc-prefs-select"
                value={draft.default_time_period ?? ""}
                onChange={(e) =>
                  setDraft({ ...draft, default_time_period: e.target.value || null })
                }
              >
                <option value="">— no default —</option>
                {TIME_PERIODS.map((t) => (
                  <option key={t.value} value={t.value}>
                    {t.label}
                  </option>
                ))}
              </select>
            </div>

          </div>
        )}

        <div className="mc-prefs-actions">
          <button className="mc-prefs-clear" onClick={handleClear} disabled={saving}>
            Clear all
          </button>
          <div className="mc-prefs-action-right">
            {savedBanner && <span className="mc-prefs-saved">✓ Saved</span>}
            <button className="mc-prefs-cancel" onClick={onClose}>
              Close
            </button>
            <button
              className="mc-prefs-save"
              onClick={handleSave}
              disabled={saving || !loaded}
            >
              {saving ? "Saving..." : "Save"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
