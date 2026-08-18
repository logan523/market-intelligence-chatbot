import { describe, it, expect } from "vitest";
import { buildActions } from "./WelcomeExplorer";

// the stakeholder 6/29 — every entry chip now PREFILLS the composer with a follow-up starter
// (like "Comp a parcel"), so each one asks "what do you want?" instead of firing
// a canned, state-guessed query. "Find Opportunities" was removed (overlapped
// "Market Snapshot"). Net: 4 chips, all prefill, none state-personalized.
describe("buildActions — welcome chips (the stakeholder 6/29 follow-ups)", () => {
  it("returns 4 chips with 'Comp a parcel' pinned first", () => {
    const a = buildActions(null);
    expect(a).toHaveLength(4);
    expect(a[0].title).toBe("Comp a parcel");
  });

  it("no longer offers 'Find Opportunities' (removed — overlapped Market Snapshot)", () => {
    expect(buildActions(null).some((c) => c.title === "Find Opportunities")).toBe(false);
  });

  it("EVERY chip prefills the composer (asks a follow-up, never auto-sends)", () => {
    const a = buildActions(null);
    expect(a.every((c) => c.prefill === true)).toBe(true);
  });

  it("each chip prefills with its follow-up starter text", () => {
    const byTitle = Object.fromEntries(buildActions(null).map((c) => [c.title, c.query]));
    expect(byTitle["Comp a parcel"]).toBe("Comp a parcel: ");
    expect(byTitle["Market Snapshot"]).toBe("Market snapshot for: ");
    expect(byTitle["Compare Markets"]).toBe("Compare markets: ");
    expect(byTitle["Find a land realtor"]).toBe("find the best land realtor in ");
  });

  it("chips are no longer state-personalized — identical regardless of focus_states", () => {
    const withPrefs = buildActions({ focus_states: ["TN", "TX"] } as never);
    const without = buildActions(null);
    expect(withPrefs.map((c) => c.query)).toEqual(without.map((c) => c.query));
  });

  it("WS3-L2 — each chip carries its known intent (market chips → answerable)", () => {
    const byTitle = Object.fromEntries(buildActions(null).map((c) => [c.title, c.intent]));
    expect(byTitle["Comp a parcel"]).toBe("comp_search");
    expect(byTitle["Market Snapshot"]).toBe("answerable");
    expect(byTitle["Compare Markets"]).toBe("answerable");
    expect(byTitle["Find a land realtor"]).toBe("realtor_search");
  });
});
