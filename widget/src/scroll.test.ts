import { describe, it, expect } from "vitest";
import {
  isNearBottom,
  nextPinnedState,
  REPIN_AT_BOTTOM_PX,
  UNPIN_AWAY_PX,
  UPWARD_INTENT_PX,
} from "./scroll";

// the stakeholder 6/29 — the gate that decides whether streaming may auto-scroll. True only
// when the user is at/near the bottom; false once they scroll up to read.
describe("isNearBottom — streaming auto-scroll gate", () => {
  it("true when pinned exactly at the bottom (distance 0)", () => {
    expect(isNearBottom(1000, 800, 200)).toBe(true); // 1000-800-200 = 0
  });

  it("true within the default 80px threshold (small content jitter)", () => {
    expect(isNearBottom(1000, 740, 200)).toBe(true); // distance 60 <= 80
  });

  it("false when the user has scrolled up beyond the threshold", () => {
    expect(isNearBottom(1000, 300, 200)).toBe(false); // distance 500 > 80
  });

  it("true at the exact threshold boundary (distance == threshold)", () => {
    expect(isNearBottom(1000, 720, 200)).toBe(true); // distance 80 <= 80
  });

  it("false just past the boundary", () => {
    expect(isNearBottom(1000, 719, 200)).toBe(false); // distance 81 > 80
  });

  it("respects a custom threshold", () => {
    expect(isNearBottom(1000, 600, 200, 250)).toBe(true); // distance 200 <= 250
    expect(isNearBottom(1000, 600, 200, 150)).toBe(false); // distance 200 > 150
  });
});

// the stakeholder 7/20 #2 / the maintainer QA 7/21-22 — the HYSTERESIS machine that replaced the single
// isNearBottom re-pin. The old handler re-pinned anywhere within 80px, so a small
// scroll-up during a stream was overwritten by the next token ("sticky, have to
// scroll up a lot"). nextPinnedState re-pins ONLY at the true bottom and holds the
// state in the neutral band, so a small scroll-up sticks. Paired with a synchronous
// ref gate in ChatPanel (unit-untestable — the browser-QA / streaming e2e own that).
describe("nextPinnedState — sticky-scroll hysteresis machine", () => {
  const at = (distanceFromBottom: number) => ({
    scrollHeight: 1000,
    clientHeight: 200,
    scrollTop: 1000 - 200 - distanceFromBottom, // so 1000-200-scrollTop == distance
  });

  it("a clear USER upward move unpins, even from the neutral band", () => {
    // The exact the maintainer case: pinned, user nudges up 30px (neutral band, NOT past 80).
    // The old isNearBottom(80) re-pinned here; the machine unpins on the upward move.
    expect(
      nextPinnedState({
        ...at(30),
        prevScrollTop: 1000 - 200 - 0, // was at the bottom
        wasPinned: true,
        isProgrammatic: false,
      }),
    ).toBe(false);
  });

  it("an upward move smaller than UPWARD_INTENT_PX is jitter, not intent", () => {
    const jitter = UPWARD_INTENT_PX - 1; // just below the intent floor
    const prevScrollTop = 1000 - 200 - 0; // at the bottom
    const res = nextPinnedState({
      scrollHeight: 1000,
      clientHeight: 200,
      scrollTop: prevScrollTop - jitter, // nudged up < intent → not a real upward move
      prevScrollTop,
      wasPinned: true,
      isProgrammatic: false,
    });
    // Still within REPIN_AT_BOTTOM_PX(8) of the bottom → holds pinned (jitter ignored).
    expect(res).toBe(true);
  });

  it("ignores our own programmatic settle events — never re-pins on them", () => {
    // A programmatic autoscroll settle lands near the bottom; must NOT flip an
    // unpinned user back to pinned (that re-pin-on-settle was half the sticky loop).
    expect(
      nextPinnedState({
        ...at(2),
        prevScrollTop: 1000 - 200 - 40, // moved DOWN toward bottom (not upward)
        wasPinned: false,
        isProgrammatic: true,
      }),
    ).toBe(false);
  });

  it("re-pins ONLY at the true bottom (<= REPIN_AT_BOTTOM_PX)", () => {
    const downward = 1000 - 200 - 400; // prev far up → this is a DOWNWARD move
    expect(
      nextPinnedState({ ...at(REPIN_AT_BOTTOM_PX), prevScrollTop: downward, wasPinned: false, isProgrammatic: false }),
    ).toBe(true); // exactly at the re-pin boundary → rejoin live
    expect(
      nextPinnedState({ ...at(REPIN_AT_BOTTOM_PX + 1), prevScrollTop: downward, wasPinned: false, isProgrammatic: false }),
    ).toBe(false); // one px shy of the bottom → still unpinned (neutral band, held)
  });

  it("unpins when clearly scrolled away (> UNPIN_AWAY_PX)", () => {
    const downward = 1000 - 200 - 400;
    expect(
      nextPinnedState({ ...at(UNPIN_AWAY_PX + 1), prevScrollTop: downward, wasPinned: true, isProgrammatic: false }),
    ).toBe(false);
  });

  it("HOLDS state in the neutral band — the anti-stickiness property", () => {
    const d = 40; // 8 < 40 <= 80, a small non-upward settle in the band
    const downward = 1000 - 200 - 400; // not an upward move
    // Was unpinned → stays unpinned (a token growing the content by ~40px must NOT
    // re-pin a user who scrolled up — the whole bug).
    expect(
      nextPinnedState({ ...at(d), prevScrollTop: downward, wasPinned: false, isProgrammatic: false }),
    ).toBe(false);
    // Was pinned → stays pinned (normal streaming jitter keeps following the stream).
    expect(
      nextPinnedState({ ...at(d), prevScrollTop: downward, wasPinned: true, isProgrammatic: false }),
    ).toBe(true);
  });
});
