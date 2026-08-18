// the stakeholder 6/29 — "stuck on scroll": while a response streams, the chat auto-scrolled
// to the bottom on every token, so a user who scrolled up to read got yanked back
// down. We now only auto-scroll when the view is already near the bottom. Pure +
// exported so the threshold logic is unit-tested (the effect that uses it lives in
// ChatPanel and needs a real browser to exercise scroll geometry).
export function isNearBottom(
  scrollHeight: number,
  scrollTop: number,
  clientHeight: number,
  threshold = 80,
): boolean {
  return scrollHeight - scrollTop - clientHeight <= threshold;
}

// the stakeholder 7/20 #2 / the maintainer QA 7/21-22 — the scroll STILL felt "sticky to the bottom":
// you had to fling up a lot before the view moved, then it scrolled normally. The
// root cause was NOT the threshold value. It was that the per-token autoscroll
// effect gated on React STATE (isPinnedToBottom), which lags a frame, while the
// stream hard-set scrollTop to the bottom on every token. A small scroll-up
// unpinned in state, but the next token's effect ran BEFORE that state committed
// and snapped the view back; only a fling past the ~80px band ever escaped. The
// five prior patches (smooth->instant, timer->scrollend, wheel/touch handlers,
// upward-move unpin) all tuned symptoms around this one race.
//
// The cure is two parts:
//   1. ChatPanel gates the autoscroll on a SYNCHRONOUS ref (isPinnedRef), written
//      in the same tick as the wheel/scroll/touch gesture — so an upward move takes
//      effect on the very next token, no frame of lag, no fling required.
//   2. This HYSTERESIS machine drives that ref from the onScroll handler: re-pin
//      ONLY at the true bottom, never anywhere inside the band.
//        - re-pin ONLY at the true bottom (<= REPIN_AT_BOTTOM_PX)  → "scroll down to rejoin"
//        - unpin on a clear user upward move, or when clearly away (> UNPIN_AWAY_PX)
//        - LEAVE the pin state UNCHANGED in the neutral band between → don't fight the user
//
// Pure + exported so the machine is unit-tested without a browser (jsdom can't
// render scroll geometry, and the mocked Playwright SSE delivers the whole body at
// once so the streaming spring never reproduces in unit-land — which is exactly why
// the prior patches kept missing it; the real gate is browser QA on a live stream).
export const REPIN_AT_BOTTOM_PX = 8;
export const UNPIN_AWAY_PX = 80;
// A user upward move smaller than this is jitter/settle, not intent.
export const UPWARD_INTENT_PX = 4;

export interface PinStateInputs {
  scrollHeight: number;
  scrollTop: number;
  clientHeight: number;
  /** scrollTop from the previous scroll event, to detect a user upward move. */
  prevScrollTop: number;
  /** the current pin state, read synchronously from isPinnedRef (never stale). */
  wasPinned: boolean;
  /** true when this scroll event came from our own autoscroll, not the user. */
  isProgrammatic: boolean;
}

export function nextPinnedState({
  scrollHeight,
  scrollTop,
  clientHeight,
  prevScrollTop,
  wasPinned,
  isProgrammatic,
}: PinStateInputs): boolean {
  // A clear USER upward move = taking over to read back → unpin. Our own
  // programmatic autoscroll only ever moves DOWN toward the bottom, so it never
  // trips this; honoring it BEFORE the programmatic check means a scrollbar-drag /
  // keyboard / trackpad scroll-up unpins even while the auto-scroll guard is armed.
  if (scrollTop < prevScrollTop - UPWARD_INTENT_PX) return false;
  // Otherwise ignore the settling scroll events our own autoscroll generates —
  // never let them re-pin (that re-pin-on-settle was half the old sticky loop).
  if (isProgrammatic) return wasPinned;
  const distanceFromBottom = scrollHeight - scrollTop - clientHeight;
  if (distanceFromBottom <= REPIN_AT_BOTTOM_PX) return true; // at the true bottom → rejoin live
  if (distanceFromBottom > UNPIN_AWAY_PX) return false; // clearly scrolled away → stay unpinned
  return wasPinned; // neutral band → hold state, don't fight the user
}
