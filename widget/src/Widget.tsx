import React, { useRef, useState } from "react";
import { ChatPanel } from "./ChatPanel";
import { useAuth } from "./hooks/useAuth";
import { useDraggable } from "./hooks/useDraggable";

// Phase 14e (5/7) — three-state panel sizing.
// `compact` = 340×440 (default for users who explicitly shrunk pre-Phase-7L).
// `expanded` = 640×720 capped to viewport. Default since Phase 7L per the stakeholder.
// `fullscreen` = 100vw × 100vh, no border. Phase 14e for "fit my screen" ask.
export type PanelSize = "compact" | "expanded" | "fullscreen";

const PANEL_SIZE_KEY = "mc-chat-panel-size";
const LEGACY_EXPANDED_KEY = "mc-chat-expanded";

function getInitialPanelSize(): PanelSize {
  // Phase 14e migration — read the new key first, fall back to the
  // legacy boolean key for users mid-session, default to expanded.
  try {
    const stored = sessionStorage.getItem(PANEL_SIZE_KEY);
    if (stored === "compact" || stored === "expanded" || stored === "fullscreen") {
      return stored as PanelSize;
    }
    // Phase 7L → 14e migration: legacy key was "0" (compact) or "1" (expanded).
    // Read once + drop so we don't keep two keys around.
    const legacy = sessionStorage.getItem(LEGACY_EXPANDED_KEY);
    if (legacy !== null) {
      sessionStorage.removeItem(LEGACY_EXPANDED_KEY);
      return legacy === "0" ? "compact" : "expanded";
    }
    return "expanded"; // Phase 7L default — the stakeholder's "big popup" preference
  } catch {
    return "expanded";
  }
}

// Phase 14e (5/7) — cycle compact → expanded → fullscreen → compact.
// Mirrors browser-window controls (minimize / maximize / restore-down).
function nextPanelSize(current: PanelSize): PanelSize {
  if (current === "compact") return "expanded";
  if (current === "expanded") return "fullscreen";
  return "compact";
}

export const Widget: React.FC = () => {
  const [isOpen, setIsOpen] = useState(false);
  const [panelSize, setPanelSize] = useState<PanelSize>(getInitialPanelSize);
  const { isAuthenticated } = useAuth();
  const requestCloseRef = useRef<(() => void) | null>(null);

  // Phase 23 (5/11, a reviewer) — FAB is draggable. `clickThreshold: 5`
  // means small pointer movements still fire the click (open chat);
  // intentional drags of >=5px reposition the FAB. Disabled on mobile
  // (panel is full-screen there; no point relocating the FAB).
  // Phase 27.G (5/15) — `edgeMargin: 0` keeps the entire FAB on
  // screen (default 40px was designed for the panel header; FAB
  // shouldn't go partially off-screen). Position is cleared from
  // localStorage on mount so refresh resets to the bottom-right
  // default (saved within the session for the panel to read).
  const fabRef = useRef<HTMLButtonElement>(null);
  const isMobileViewport =
    typeof window !== "undefined" && window.innerWidth <= 480;
  // Phase 23.2 (5/12) — shared `mc-widget-position` key with the
  // panel below. Dragging either piece moves the entire widget;
  // single source of truth so the panel opens at the FAB's last
  // dragged location.
  const fabDrag = useDraggable(fabRef, !isMobileViewport, {
    clickThreshold: 5,
    persistKey: "mc-widget-position",
    edgeMargin: 0,  // Phase 27.G — FAB must stay fully on screen
  });

  // Phase 27.G (5/15) — reset FAB to default position on page
  // refresh. Cleared synchronously during first render so
  // useDraggable's mount effect (which runs later, after paint) sees
  // empty storage. Within a session, useDraggable writes back on
  // dragend so the panel can still read it for open direction.
  const clearedRef = useRef(false);
  if (!clearedRef.current && typeof window !== "undefined") {
    clearedRef.current = true;
    try {
      window.localStorage.removeItem("mc-widget-position");
    } catch {
      // ignore
    }
  }

  if (!isAuthenticated) return null;

  // Phase 14e.1 (5/7) — FAB is now purely "open the chat." Phase 14e
  // already added an in-panel X close button (always visible, follows
  // the panel via Phase 14d drag). The redundant fixed-corner FAB-as-X
  // gets stranded after a drag, so hide it when the panel is open.
  // The in-panel X (ChatPanel.tsx:378) is the sole close affordance.
  //
  // the stakeholder off-screen fix (6/12) — capture the FAB's REAL rect at click
  // time (it unmounts when the panel opens, so the panel can't measure
  // it). The panel positions itself from this instead of hardcoded
  // size constants that had drifted from the rendered FAB.
  const fabRectRef = useRef<{ left: number; top: number; width: number; height: number } | null>(null);
  const handleFabOpen = () => {
    const r = fabRef.current?.getBoundingClientRect();
    fabRectRef.current = r
      ? { left: r.left, top: r.top, width: r.width, height: r.height }
      : null;
    setIsOpen(true);
  };

  // Phase 23 — apply dragged offset as inline style. When the user
  // hasn't dragged (or persistence hasn't restored a position yet),
  // both left/top are null and default CSS positioning applies
  // (bottom: 24px; right: 24px). Once a position exists, override
  // top/left and clear the right/bottom anchors.
  const fabDraggedStyle: React.CSSProperties =
    fabDrag.position.left !== null && fabDrag.position.top !== null
      ? {
          left: fabDrag.position.left,
          top: fabDrag.position.top,
          right: "auto",
          bottom: "auto",
        }
      : {};

  const cyclePanelSize = () => {
    setPanelSize((prev) => {
      const next = nextPanelSize(prev);
      try {
        sessionStorage.setItem(PANEL_SIZE_KEY, next);
      } catch {
        // ignore
      }
      return next;
    });
  };

  return (
    <>
      {isOpen && (
        <ChatPanel
          onClose={() => setIsOpen(false)}
          registerCloseHandler={(fn) => { requestCloseRef.current = fn; }}
          panelSize={panelSize}
          onCyclePanelSize={cyclePanelSize}
          fabRect={fabRectRef.current}
        />
      )}
      {!isOpen && (
        <button
          ref={fabRef}
          className={`mc-fab${fabDrag.isDragging ? " mc-fab--dragging" : ""}`}
          style={fabDraggedStyle}
          onClick={handleFabOpen}
          onPointerDown={fabDrag.onPointerDown}
          aria-label="Open chat"
        >
          <svg className="mc-fab-icon" viewBox="0 0 24 24">
            <rect x="3" y="14" width="4" height="7" rx="1" />
            <rect x="10" y="10" width="4" height="11" rx="1" />
            <rect x="17" y="6" width="4" height="15" rx="1" />
          </svg>
          <div className="mc-fab-text">
            <span className="mc-fab-title">Market Intelligence</span>
            <span className="mc-fab-sub"><span className="mc-fab-dot" />LIVE · MARKET DATA</span>
          </div>
        </button>
      )}
    </>
  );
};
