import React from "react";
import type { ActiveFilters } from "./workingSet";
import { formatFilterChips } from "./workingSet";

// W2 (7/9) — the working-set bar: a slim read-only chip strip directly above
// the composer showing the filters the last answer was actually scoped by
// ("TN · DOM < 90 · 5–10 ac"). Users could never see their working set before
// — the resolver's filters were server-side only.
//
// Deliberately read-only at MVP; the API is already shaped for editability:
// pass `onRemoveFilter` and each chip grows an ×, pass `onUndo` and the Undo
// button renders (W3 wires it). Renders NOTHING when there are no chips —
// the welcome state stays clean.
interface Props {
  filters: ActiveFilters | null;
  onRemoveFilter?: (key: string) => void;
  onUndo?: () => void;
  disabled?: boolean;
}

export const WorkingSetBar: React.FC<Props> = ({
  filters,
  onRemoveFilter,
  onUndo,
  disabled,
}) => {
  const chips = formatFilterChips(filters);
  if (!chips.length) return null;
  return (
    <div className="mc-workingset" data-testid="mc-workingset">
      <span className="mc-workingset-label">Working set</span>
      <div className="mc-workingset-chips">
        {chips.map((c) => (
          <span key={c.key} className="mc-workingset-chip">
            {c.label}
            {onRemoveFilter && (
              <button
                className="mc-workingset-chip-x"
                aria-label={`Remove ${c.label}`}
                disabled={disabled}
                onClick={() => onRemoveFilter(c.key)}
              >
                ×
              </button>
            )}
          </span>
        ))}
      </div>
      {onUndo && (
        <button
          className="mc-workingset-undo"
          disabled={disabled}
          onClick={onUndo}
          title="Back to the previous working set"
        >
          ↩ Undo
        </button>
      )}
    </div>
  );
};
