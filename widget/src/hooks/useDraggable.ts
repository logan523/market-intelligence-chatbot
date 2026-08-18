import { useCallback, useEffect, useRef, useState } from "react";

/**
 * Phase 14d (5/6) — pointer-event drag hook for the chat panel.
 * Phase 23 (5/11, a reviewer) — extended with `clickThreshold` and
 * `persistKey` so the same hook can drive both the panel (Phase 14d
 * behavior: drag immediately on pointerdown) and the FAB (new
 * behavior: drag activates only after the pointer moves past a
 * threshold, otherwise the click handler fires as normal).
 *
 * Pointer Events vs. mouse + touch
 * --------------------------------
 * One handler set works for mouse, touch, and pen. We use
 * `setPointerCapture` so the drag continues even if the cursor
 * leaves the element. Capture is deferred until drag activates
 * (clickThreshold > 0) so the click event still fires on the
 * original target when the user only meant to click.
 *
 * Viewport clamping
 * -----------------
 * The element must not be dragged off-screen. We compute bounds from
 * `panelRef.current.getBoundingClientRect()` and `window.innerWidth/
 * innerHeight`, keeping at least `MIN_HEADER_VISIBLE` px of the
 * element reachable on every edge so the user can always grab it
 * back.
 *
 * Mobile
 * ------
 * Mobile (panel is full-screen via the `@media (max-width: 480px)`
 * rule in main.tsx) doesn't need draggability and the math goes
 * weird when width === viewport width. Caller should pass
 * `enabled: false` on mobile breakpoints.
 *
 * Persistence (Phase 23)
 * ----------------------
 * When `persistKey` is set, the position is read from localStorage
 * on mount (clamped to current viewport), written on dragend, and
 * re-clamped on `window.resize` events. The Phase 14d "reset each
 * open" behavior is preserved when `persistKey` is null/undefined —
 * the existing ChatPanel call site opts in to persistence via the
 * new option.
 */

export interface DraggablePosition {
  /** CSS `left` value in px, or `null` to fall back to default CSS. */
  left: number | null;
  /** CSS `top` value in px, or `null` to fall back to default CSS. */
  top: number | null;
}

export interface UseDraggableOptions {
  /** Minimum pointer movement (px) before drag activates. Below this
   *  threshold, pointerup fires the element's click handler as
   *  normal. Default 0 (drag immediately on pointerdown — Phase 14d
   *  behavior). The FAB uses 5 to preserve click-to-open. */
  clickThreshold?: number;
  /** localStorage key for position persistence. When set, position
   *  is read on mount + clamped to viewport, written on dragend,
   *  re-clamped on `window.resize`. Default null (no persistence). */
  persistKey?: string | null;
  /** Phase 23.4 — fires when a real drag completes (i.e., movement
   *  exceeded `clickThreshold`). Receives the final position. Lets
   *  the caller derive related state — e.g. ChatPanel reads its own
   *  position and writes the inverse FAB position back to localStorage
   *  so dragging the panel header also moves the FAB anchor. */
  onDragEnd?: (position: DraggablePosition) => void;
  /** Phase 27.G (5/15) — px of the element that must remain visible on
   *  each edge of the viewport. 0 = entire element stays on screen
   *  (FAB). Defaults to MIN_HEADER_VISIBLE (40) for the panel so users
   *  can always grab the header to drag it back. */
  edgeMargin?: number;
}

export interface DraggableState {
  position: DraggablePosition;
  isDragging: boolean;
  /** Attach to the drag-handle element (e.g. the panel header). */
  onPointerDown: (e: React.PointerEvent) => void;
  /** Reset to default position (clears the in-memory offset). When
   *  `persistKey` is set, this does NOT clear localStorage — the
   *  next mount will restore the persisted value. Use
   *  `clearPersistedDraggablePosition(key)` for a full reset. */
  reset: () => void;
  /** Phase 23.4 — imperatively set the position. Used by ChatPanel
   *  to seed the panel's initial position from a computation (FAB
   *  position + viewport + dynamic open direction) AFTER the panel
   *  is mounted and getBoundingClientRect is available. */
  setPosition: (position: DraggablePosition) => void;
}

const MIN_HEADER_VISIBLE = 40;
/** Phase 26.I (5/13) — minimum gap between the panel's bottom edge and
 *  the viewport bottom. the maintainer reported the expanded panel can slip
 *  below the visible area after a drag near the bottom edge. We pull
 *  the panel up so the entire element fits inside the viewport, with
 *  a small breathing margin so it doesn't kiss the chrome boundary. */
const BOTTOM_MARGIN = 8;

/** Don't initiate drag when the user is interacting with these
 *  controls (close button, expand button, send button, the text
 *  input, anchor links inside bot prose). The handler walks up from
 *  the event target — stopping BEFORE the drag-handler element
 *  itself — looking for a matching tag/role/data attribute.
 *
 *  Why stop at the handler element: the handler element itself may
 *  be a button (e.g. the FAB). If we walked past it, every drag on
 *  the FAB would be ignored because the FAB tag is `<button>`. By
 *  stopping early, we still catch inner buttons (close X inside the
 *  panel header) but allow the FAB-as-drag-handle case to proceed. */
function shouldIgnoreDragOrigin(
  target: EventTarget | null,
  stopAt: EventTarget | null,
): boolean {
  let el: HTMLElement | null = target as HTMLElement | null;
  const stop = stopAt as HTMLElement | null;
  while (el && el !== stop) {
    const tag = el.tagName?.toLowerCase();
    if (
      tag === "button" ||
      tag === "input" ||
      tag === "a" ||
      tag === "select" ||
      tag === "textarea" // Phase 23 — chat input must never start a drag
    ) {
      return true;
    }
    if (el.getAttribute?.("role") === "button") return true;
    if (el.dataset?.lpNoDrag === "true") return true;
    el = el.parentElement;
  }
  return false;
}

/** Clamp a candidate position so the element fits inside the viewport.
 *
 *  Horizontal: MIN_HEADER_VISIBLE px of the element must stay reachable
 *  on each side. The element may extend past the viewport edges so
 *  long as some part of it is grab-able.
 *
 *  Vertical: Phase 26.I (5/13). The whole element must fit inside the
 *  viewport when the viewport is taller than the element. If the
 *  element is taller than the viewport (rare — only the expanded panel
 *  on a very short window), top is pinned to 0 so the top edge stays
 *  visible (the user can scroll content inside the panel; we can't fit
 *  both edges).
 *
 *  Before 26.I, `maxTop = viewportHeight - MIN_HEADER_VISIBLE` allowed
 *  the panel bottom to extend below the visible area (the maintainer 5/13 bug
 *  report — expanded panel slipping below screen edge). */
function clampPosition(
  left: number,
  top: number,
  elementWidth: number,
  elementHeight: number,
  viewportWidth: number,
  viewportHeight: number,
  edgeMargin: number = MIN_HEADER_VISIBLE,
): { left: number; top: number } {
  // Phase 27.G (5/15) — `edgeMargin` controls how many px of the
  // element must stay visible at each edge. 0 = entire element stays
  // on screen (FAB). Default 40 = at least the header is grab-able
  // (panel). The old constant MIN_HEADER_VISIBLE is now the default
  // for backward compat.
  //
  // When edgeMargin > 0: at least edgeMargin px of the element must
  // remain visible on each side (panel — user can always grab the
  // header to pull it back). minLeft = edgeMargin - elementWidth
  // allows the element to go partially off-screen.
  //
  // When edgeMargin == 0: the element must stay fully on screen
  // (FAB — no part of the button should go off-screen).
  const minLeft = edgeMargin <= 0 ? 0 : edgeMargin - elementWidth;
  const maxLeft = edgeMargin <= 0
    ? viewportWidth - elementWidth
    : viewportWidth - edgeMargin;
  const minTop = edgeMargin <= 0 ? 0 : edgeMargin;
  // When the element is taller than the viewport, we cannot satisfy
  // both edges; clamp top to 0 so the top edge stays visible.
  const fitsInViewport = elementHeight + BOTTOM_MARGIN <= viewportHeight;
  const maxTop = fitsInViewport
    ? viewportHeight - elementHeight - BOTTOM_MARGIN
    : 0;
  // Note: maxLeft can be smaller than minLeft on tiny viewports.
  // Math.min(maxLeft, Math.max(minLeft, left)) preserves the
  // invariant that `left >= minLeft` even in that pathological case.
  return {
    left: Math.min(maxLeft, Math.max(minLeft, left)),
    top: Math.min(maxTop, Math.max(minTop, top)),
  };
}

/** Returns a position with non-null numeric coordinates, or null if
 *  the stored value is absent / malformed. Narrower than
 *  `DraggablePosition` so the caller can pass coords to
 *  `clampPosition` without TS null checks. */
function readPersistedPosition(
  key: string | null,
): { left: number; top: number } | null {
  if (!key || typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (typeof parsed?.left !== "number" || typeof parsed?.top !== "number") {
      return null;
    }
    if (!isFinite(parsed.left) || !isFinite(parsed.top)) return null;
    return { left: parsed.left, top: parsed.top };
  } catch {
    return null;
  }
}

function writePersistedPosition(
  key: string | null,
  position: DraggablePosition,
): void {
  if (!key || typeof window === "undefined") return;
  if (position.left === null || position.top === null) return;
  try {
    window.localStorage.setItem(
      key,
      JSON.stringify({ left: position.left, top: position.top }),
    );
  } catch {
    // localStorage may be full or disabled; ignore — position resets
    // on next mount in that case.
  }
}

/** Phase 23 — exported helper for callers that want a full reset
 *  including the persisted value. Not used internally; intended for
 *  future "reset position" UI affordance. */
export function clearPersistedDraggablePosition(key: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(key);
  } catch {
    // ignore
  }
}

export function useDraggable(
  panelRef: React.RefObject<HTMLElement>,
  enabled: boolean = true,
  options: UseDraggableOptions = {},
): DraggableState {
  const clickThreshold = options.clickThreshold ?? 0;
  const persistKey = options.persistKey ?? null;
  const onDragEnd = options.onDragEnd;
  const edgeMargin = options.edgeMargin ?? MIN_HEADER_VISIBLE;

  // Phase 23.4 — onDragEnd is captured in a ref so updates to the
  // callback don't re-create the onPointerDown closure (which would
  // re-bind the listener on the FAB every render).
  const onDragEndRef = useRef(onDragEnd);
  useEffect(() => {
    onDragEndRef.current = onDragEnd;
  }, [onDragEnd]);

  const [position, setPosition] = useState<DraggablePosition>({
    left: null,
    top: null,
  });
  const [isDragging, setIsDragging] = useState(false);

  // Refs hold mutable drag state without re-rendering on every move.
  const dragOriginRef = useRef<{ x: number; y: number } | null>(null);
  const panelOriginRef = useRef<{ left: number; top: number } | null>(null);
  const activePointerRef = useRef<number | null>(null);

  // Phase 23 — restore persisted position on mount. Re-clamps against
  // current viewport so an old position from a larger window doesn't
  // park the element off-screen.
  useEffect(() => {
    if (!persistKey) return;
    const saved = readPersistedPosition(persistKey);
    if (!saved) return;
    const el = panelRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const clamped = clampPosition(
      saved.left,
      saved.top,
      rect.width,
      rect.height,
      window.innerWidth,
      window.innerHeight,
      edgeMargin,
    );
    setPosition(clamped);
    // If the clamp moved the position, persist the corrected value.
    if (clamped.left !== saved.left || clamped.top !== saved.top) {
      writePersistedPosition(persistKey, clamped);
    }
    // Only run on mount; persistKey is treated as stable per instance.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Phase 23 — viewport-resize re-clamping. When the user shrinks
  // their browser window, a previously valid position may now be
  // off-screen; pull it back inside the visible area.
  useEffect(() => {
    if (!enabled) return;
    const onResize = () => {
      const el = panelRef.current;
      if (!el) return;
      setPosition((prev) => {
        if (prev.left === null || prev.top === null) return prev;
        const rect = el.getBoundingClientRect();
        const clamped = clampPosition(
          prev.left,
          prev.top,
          rect.width,
          rect.height,
          window.innerWidth,
          window.innerHeight,
          edgeMargin,
        );
        if (clamped.left === prev.left && clamped.top === prev.top) {
          return prev;
        }
        if (persistKey) writePersistedPosition(persistKey, clamped);
        return clamped;
      });
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [enabled, panelRef, persistKey]);

  const reset = useCallback(() => {
    setPosition({ left: null, top: null });
    setIsDragging(false);
    dragOriginRef.current = null;
    panelOriginRef.current = null;
    activePointerRef.current = null;
  }, []);

  // The whole drag lifecycle (pointerdown → move → up) lives inside
  // `onPointerDown` so that listeners are bound + released per-drag.
  // This avoids a long-lived window listener that would have to gate
  // on isDragging via state (which is stale inside closures).
  const onPointerDown = useCallback(
    (e: React.PointerEvent) => {
      if (!enabled) return;
      if (shouldIgnoreDragOrigin(e.target, e.currentTarget)) return;
      const el = panelRef.current;
      if (!el) return;

      const rect = el.getBoundingClientRect();
      panelOriginRef.current = { left: rect.left, top: rect.top };
      dragOriginRef.current = { x: e.clientX, y: e.clientY };
      activePointerRef.current = e.pointerId;
      const captureTarget = e.currentTarget as HTMLElement;

      // Local-to-this-drag activation flag. When `clickThreshold === 0`
      // (Phase 14d behavior) the drag activates immediately; otherwise
      // we wait for pointer movement past the threshold.
      let dragActive = clickThreshold === 0;

      const onMove = (ev: PointerEvent) => {
        if (
          activePointerRef.current !== null &&
          ev.pointerId !== activePointerRef.current
        ) {
          return;
        }
        const origin = dragOriginRef.current;
        const panelOrigin = panelOriginRef.current;
        const elNow = panelRef.current;
        if (!origin || !panelOrigin || !elNow) return;

        if (!dragActive) {
          // Phase 23 — click-vs-drag disambiguation. Only activate
          // when both axes have moved < threshold AND the user has
          // moved at least `clickThreshold` px on either axis.
          const dxAbs = Math.abs(ev.clientX - origin.x);
          const dyAbs = Math.abs(ev.clientY - origin.y);
          if (dxAbs < clickThreshold && dyAbs < clickThreshold) return;
          // Threshold met. Take pointer capture so the drag survives
          // pointer leaving the element, and flip into active drag.
          try {
            captureTarget.setPointerCapture(ev.pointerId);
          } catch {
            // Some older browsers throw on touch pointers; safe to ignore.
          }
          dragActive = true;
          setIsDragging(true);
          // Fall through to the position update below.
        }

        const dx = ev.clientX - origin.x;
        const dy = ev.clientY - origin.y;
        const rectNow = elNow.getBoundingClientRect();
        const clamped = clampPosition(
          panelOrigin.left + dx,
          panelOrigin.top + dy,
          rectNow.width,
          rectNow.height,
          window.innerWidth,
          window.innerHeight,
          edgeMargin,
        );
        setPosition(clamped);
      };

      const onUp = (ev: PointerEvent) => {
        if (
          activePointerRef.current !== null &&
          ev.pointerId !== activePointerRef.current
        ) {
          return;
        }
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);

        if (dragActive && persistKey) {
          // Capture latest position via functional setter — synchronous
          // localStorage write inside the setter; return prev unchanged.
          setPosition((prev) => {
            writePersistedPosition(persistKey, prev);
            return prev;
          });
        }
        if (dragActive && onDragEndRef.current) {
          // Phase 23.4 (5/12) — emit drag-end so ChatPanel can convert
          // panel-position deltas into FAB-position updates (the FAB +
          // panel share one anchor; panel renders with dynamic
          // direction from FAB position).
          const cb = onDragEndRef.current;
          setPosition((prev) => {
            cb(prev);
            return prev;
          });
        }
        if (dragActive) {
          // Phase 23.2 (5/12) — suppress the synthetic `click` event
          // that fires AFTER a real drag completes. Browsers fire a
          // click on pointerup when the gesture started + ended on the
          // same element; combined with `setPointerCapture`, that's
          // exactly what happens after a successful drag. Without this
          // suppression, dragging the FAB triggers `onClick` →
          // `handleFabOpen` and the chat opens unintentionally right
          // after release.
          //
          // We register a capture-phase one-shot click handler that
          // calls preventDefault + stopPropagation on the next click,
          // then removes itself. A 100ms setTimeout fallback removes
          // the listener if no click fires, so we never swallow an
          // unrelated click later.
          const suppressClick = (clickEv: Event) => {
            clickEv.preventDefault();
            clickEv.stopPropagation();
            window.removeEventListener("click", suppressClick, true);
          };
          window.addEventListener("click", suppressClick, true);
          window.setTimeout(() => {
            window.removeEventListener("click", suppressClick, true);
          }, 100);
        }
        setIsDragging(false);
        dragOriginRef.current = null;
        panelOriginRef.current = null;
        activePointerRef.current = null;
        // Note: when `dragActive` stayed false, the native click event
        // fires AFTER this pointerup on the original target. We did
        // NOT preventDefault on pointerdown (in the clickThreshold > 0
        // branch), so the button's onClick handler runs as intended.
      };

      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);

      if (clickThreshold === 0) {
        // Phase 14d behavior — immediate drag. Capture pointer + flip
        // state + prevent default (no click event ever fires for the
        // panel header, which is the desired UX).
        try {
          captureTarget.setPointerCapture(e.pointerId);
        } catch {
          // ignore
        }
        setIsDragging(true);
        e.preventDefault();
      }
      // When clickThreshold > 0, we intentionally do NOT preventDefault
      // here. If the user releases the pointer without moving past the
      // threshold, the browser fires a normal click on the original
      // target — which is what we want for the FAB (click to open).
    },
    [enabled, panelRef, clickThreshold, persistKey],
  );

  return {
    position,
    isDragging,
    onPointerDown,
    reset,
    setPosition,
  };
}
