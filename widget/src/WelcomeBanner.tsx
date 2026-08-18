import React from "react";
import type { WelcomePayload } from "./api/welcome";

interface Props {
  payload: WelcomePayload;
  onDismiss: () => void;
  // B4 (7/10) — return-surface payoff: rows are TAPPABLE; a tap sends
  // "Market snapshot for: {county}" (the chip-skip prefix, so it resolves
  // deterministically). Optional so existing render sites keep working.
  onRowTap?: (county: string) => void;
}

/**
 * Phase 5C, PR-B: welcome banner rendered above the empty-state
 * WelcomeExplorer when a returning user opens the widget and we have
 * personalized diffs or recent global outliers to show.
 *
 * Dismissible — a session-scoped flag in ChatPanel prevents re-show
 * within the same tab session. Honest framing: always show the
 * snapshot_date in the headline so the user knows the staleness.
 */
export const WelcomeBanner: React.FC<Props> = ({
  payload, onDismiss, onRowTap,
}) => {
  const { greeting, personalized, recent_changes, snapshot_date, continuity_hint } = payload;
  const hasChanges = recent_changes && recent_changes.length > 0;

  // Format the snapshot date as a human-readable "as of Sun Apr 14" line.
  const asOfLabel = snapshot_date ? formatSnapshotDate(snapshot_date) : null;

  const orderedChanges = hasChanges ? recent_changes : [];

  return (
    <div
      className="mc-welcome-banner"
      role="region"
      aria-label="Welcome banner"
    >
      <div className="mc-welcome-banner-header">
        <div className="mc-welcome-banner-greeting">
          {greeting}
          {asOfLabel && (
            <span className="mc-welcome-banner-asof"> ({asOfLabel})</span>
          )}
        </div>
        <button
          className="mc-welcome-banner-dismiss"
          onClick={onDismiss}
          aria-label="Dismiss welcome banner"
        >
          ×
        </button>
      </div>
      {/* Phase 6: cross-session continuity hint, rendered subtly above the diff list */}
      {continuity_hint && (
        <div className="mc-welcome-banner-continuity">{continuity_hint}</div>
      )}
      {hasChanges && (
        <ul className="mc-welcome-banner-list">
          {orderedChanges.map((c, i) => {
            const inner = (
              <>
                <span className="mc-welcome-banner-county">
                  {c.county}
                </span>{" "}
                <span className="mc-welcome-banner-metric">{c.metric}</span>{" "}
                <span
                  className={`mc-welcome-banner-change mc-welcome-banner-change--${c.direction}`}
                >
                  {c.direction === "up" ? "▲" : "▼"} {formatChangePct(c.change_pct)}
                </span>
              </>
            );
            return (
              <li key={i} className="mc-welcome-banner-item">
                {onRowTap ? (
                  <button
                    type="button"
                    className="mc-welcome-banner-row-btn"
                    onClick={() => onRowTap(c.county)}
                    aria-label={`Market snapshot for ${c.county}`}
                  >
                    {inner}
                  </button>
                ) : (
                  inner
                )}
              </li>
            );
          })}
        </ul>
      )}
      {!personalized && hasChanges && (
        <div className="mc-welcome-banner-footer">
          Based on market-wide movement over recent months.
        </div>
      )}
    </div>
  );
};

function formatSnapshotDate(iso: string): string {
  // "2026-04-14" → "as of Tue Apr 14"
  try {
    const d = new Date(iso + "T00:00:00");
    return `as of ${d.toLocaleDateString("en-US", {
      weekday: "short",
      month: "short",
      day: "numeric",
    })}`;
  } catch {
    return `as of ${iso}`;
  }
}

function formatChangePct(pct: number): string {
  const abs = Math.abs(pct);
  return `${abs.toFixed(0)}%`;
}
