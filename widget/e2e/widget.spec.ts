import { test, expect } from "@playwright/test";
import { mockChat, mockHistory, makeConversations, openWidget } from "./mocks";

/**
 * WS4 (7/6) — real-browser regression gate for the three frontend items the stakeholder
 * flagged on 6/29 (#1 chat history, #4 follow-ups, #6 scroll-while-generating).
 * These can't have a backend oracle/Haiku gate; this suite is their gate. The
 * backend is fully mocked (e2e/mocks.ts) so the tests are deterministic.
 */
test.describe("widget frontend regressions (the stakeholder 6/29)", () => {
  test("#4 follow-ups: a welcome button prefills, and a follow-up chip sends", async ({
    page,
  }) => {
    await mockHistory(page, []);
    const chat = await mockChat(
      page,
      "The median price per acre in Marion County, FL is $81,252.",
      { followups: ["Now do Levy County, FL", "Show me sold trends"] },
    );
    await page.goto("/");
    await openWidget(page);

    // A welcome button prompts for specifics (prefills, does NOT auto-run).
    await page
      .locator(".mc-explorer-action", { hasText: "Comp a parcel" })
      .first()
      .click();
    await expect(page.locator(".mc-input")).toHaveValue(/Comp a parcel:/);

    // Run a real query → the answer carries tap-able follow-up chips.
    await page.locator(".mc-input").fill("median price per acre in Marion County FL");
    await page.locator(".mc-send-btn").click();
    const chip = page.locator(".mc-followup-chip", { hasText: "Now do Levy County" });
    await expect(chip).toBeVisible();

    // Tapping a chip sends it as the next turn.
    await chip.click();
    await expect
      .poll(() => chat.lastRequest?.message)
      .toContain("Now do Levy County, FL");
  });

  test("B1/B4: the unified rail keeps a 3-button budget, refine chips first", async ({
    page,
  }) => {
    await mockHistory(page, []);
    // Deterministic pins-off (the dev proxy would otherwise leak the local
    // backend's PINS_ENABLED state into this assertion).
    await page.route("**/chat/pins", (route) =>
      route.fulfill({ status: 404, contentType: "application/json", body: "{}" }),
    );
    await mockChat(
      page,
      "| County | DOM |\n|---|---|\n| Coffee, GA | 76 |",
      {
        metadata: {
          query_id: "q-rail", expandable: true, shown: 1, total: 1,
          table_kind: "aggregate", active_filters: { scope: { state: "GA" } },
        },
        refinements: [
          { label: "DOM < 90", refine: { merge: { dom: { operator: "<", value: 90 } } } },
          { label: "5–20 acres", refine: { merge: { acreage: { min: 5, max: 20 } } } },
          { label: "MoS < 6", refine: { merge: { mos: { operator: "<", value: 6 } } } },
        ],
        followups: ["County snapshot: Coffee, GA", "Top land agents in Coffee County, GA"],
      },
    );
    await page.goto("/");
    await openWidget(page);
    await page.locator(".mc-input").fill("fastest GA counties");
    await page.locator(".mc-send-btn").click();

    const chips = page.locator(".mc-followup-chip");
    await expect(chips.first()).toBeVisible();
    // 3-button TOTAL budget even though the server mock offered 5.
    await expect(chips).toHaveCount(3);
    // Refine chips render first with their affordance; a follow-up still
    // gets the reserved slot (refine never monopolizes the rail).
    await expect(chips.nth(0)).toHaveClass(/--refine/);
    await expect(chips.nth(1)).toHaveClass(/--refine/);
    await expect(chips.nth(2)).not.toHaveClass(/--refine/);
    await expect(chips.nth(2)).toHaveText(/County snapshot: Coffee, GA/);
  });

  test("#1 history: loading an old chat adopts its session; Load more reveals past 20", async ({
    page,
  }) => {
    const convos = makeConversations(25); // > PAGE_SIZE (20)
    const details = {
      c1: {
        id: "c1",
        session_id: "sess-c1",
        title: "Conversation 1",
        messages: [
          { id: "m1", role: "user", content: "PRIOR_MARKER median PPA in Marion County FL" },
          { id: "m2", role: "assistant", content: "The median is $81,252 per acre." },
        ],
      },
    };
    await mockHistory(page, convos, details);
    const chat = await mockChat(page, "Levy County, FL median is $56,946 per acre.");
    await page.goto("/");
    await openWidget(page);

    // Open history → the first page (20) plus a "Load more".
    await page.locator(".mc-header-history-btn").click();
    await expect(page.locator(".mc-history-panel")).toBeVisible();
    const loadMore = page.locator(".mc-history-load-more");
    await expect(loadMore).toBeVisible(); // 25 > 20 → there IS more
    await loadMore.click();
    await expect(loadMore).toHaveCount(0); // 25 < 40 → nothing dropped, no more

    // Open an OLD conversation (exact, so "Conversation 1" != "Conversation 10").
    await page
      .locator(".mc-history-list")
      .getByText("Conversation 1", { exact: true })
      .click();
    await expect(page.locator(".mc-messages")).toContainText("PRIOR_MARKER");

    // A new turn must CONTINUE that conversation's session (the stakeholder #1 fix),
    // not merge into the current one.
    await page.locator(".mc-input").fill("Now do the same for Levy County, FL");
    await page.locator(".mc-send-btn").click();
    await expect(page.locator(".mc-messages")).toContainText("Levy County, FL median");
    // Adoption proof: the request carried the loaded chat's session.
    await expect.poll(() => chat.lastRequest?.session_id).toBe("sess-c1");
    // Continuity proof: the prior turn is still on screen (no reset/merge).
    await expect(page.locator(".mc-messages")).toContainText("PRIOR_MARKER");
  });

  test("#6 scroll: scrolling up mid-answer reveals the ↓ Latest pill; clicking returns to bottom", async ({
    page,
  }) => {
    const longReply = Array.from(
      { length: 80 },
      (_, i) => `Line ${i + 1}: detailed market analysis — active listings and sold trends.`,
    ).join("\n\n");
    await mockHistory(page, []);
    await mockChat(page, longReply);
    await page.goto("/");
    await openWidget(page);

    await page.locator(".mc-input").fill("detailed market overview of Marion County FL");
    await page.locator(".mc-send-btn").click();
    await expect(page.locator(".mc-messages")).toContainText("Line 80");

    // Pinned to the bottom initially → the pill is not rendered.
    await expect(page.locator(".mc-jump-latest")).toHaveCount(0);

    // A wheel-up gesture = the user taking over to read back → pill appears
    // (exercises the M10 onWheel unpin path).
    await page
      .locator(".mc-messages")
      .dispatchEvent("wheel", { deltaY: -600, bubbles: true });
    await expect(page.locator(".mc-jump-latest")).toBeVisible();

    // Clicking the pill returns to the bottom → pill goes away.
    await page.locator(".mc-jump-latest").click();
    await expect(page.locator(".mc-jump-latest")).toHaveCount(0);
  });

  test("#2 scroll (the stakeholder 7/20): unpin on scroll-up, re-pin on return-to-bottom", async ({
    page,
  }) => {
    // the stakeholder 7/20 #2 — the "stuck at the bottom, can't scroll up while loading" bug
    // was the per-token SMOOTH autoscroll dragging the view down; it is now an
    // INSTANT jump, so scrolling up sticks. The scroll handler keeps the standard
    // state machine: scrolling away unpins (↓ Latest pill appears), returning to
    // the bottom re-pins (rejoins live) — this test guards that machine end to end
    // in a real browser. (The mid-stream yank itself can't be driven here — the
    // mock delivers the whole SSE body at once; that fix is unit/code-verified.)
    const longReply = Array.from(
      { length: 80 },
      (_, i) => `Line ${i + 1}: detailed market analysis — active listings and sold trends.`,
    ).join("\n\n");
    await mockHistory(page, []);
    await mockChat(page, longReply);
    await page.goto("/");
    await openWidget(page);

    await page.locator(".mc-input").fill("detailed market overview of Marion County FL");
    await page.locator(".mc-send-btn").click();
    await expect(page.locator(".mc-messages")).toContainText("Line 80");

    // User scrolls up → unpinned, pill appears.
    await page
      .locator(".mc-messages")
      .dispatchEvent("wheel", { deltaY: -800, bubbles: true });
    await expect(page.locator(".mc-jump-latest")).toBeVisible();

    // Scrolling back to the bottom (via a real scroll event, not the pill) RE-pins
    // — the standard "scroll down to rejoin live" convention, restored after the
    // adversarial review flagged unpin-only as a desktop-vs-touch inconsistency.
    await page.locator(".mc-messages").evaluate((el) => {
      el.scrollTop = el.scrollHeight;
      el.dispatchEvent(new Event("scroll", { bubbles: true }));
    });
    await expect(page.locator(".mc-jump-latest")).toHaveCount(0); // re-pinned
  });
});
