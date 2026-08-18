/**
 * a reviewer spec (7/28) — "Show on map" calls window.MC_OPEN_COMPS(ids, subject)
 * when the portal provides it, and falls back to the deep-link when it doesn't.
 *
 * Why the fallback is the part worth testing: the URL path re-derives comps from
 * FILTERS, which is what made the map show a different set than the answer
 * ("22 comps reported, 108 on the map"). The function path fixes that — but the
 * portal ships on its own schedule and the widget also runs outside the portal,
 * so a hard dependency would replace a wrong map with a dead button.
 */
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";

vi.mock("./ChartRenderer", () => ({ ChartRenderer: () => null }));
vi.mock("./api/csv", () => ({ downloadCsv: vi.fn() }));
vi.mock("./api/history", () => ({ submitMessageFeedback: vi.fn() }));

afterEach(() => {
  cleanup();
  delete (window as unknown as Record<string, unknown>).MC_OPEN_COMPS;
});

import { MessageBubble } from "./MessageBubble";

const MAP_URL = "https://example.com/?market_comps=abc";

// A realistic comp turn: the action row only renders for a downloadable table,
// so the fixture needs the rendered table + query_id a real comp answer carries.
function compMessage(extra: Record<string, unknown> = {}) {
  return {
    id: "m1",
    role: "assistant" as const,
    status: "done" as const,
    content: "Found 59 comparable sold parcels.\n\n"
      + "| Address | $/Acre |\n|---|---|\n| 1 Example Ln | $8,032 |",
    query: {
      query_id: "abc123",
      table_kind: "comp",
      expandable: true,
      shown: 20,
      total: 20,
      map_url: MAP_URL,
      ...extra,
    },
  };
}

function renderBubble(msg: ReturnType<typeof compMessage>) {
  render(<MessageBubble message={msg as never} />);
  return screen.getByLabelText("Show on map");
}

describe("Show on map — MC_OPEN_COMPS handoff", () => {
  it("calls the portal function with ids and subject, and does not navigate", () => {
    const spy = vi.fn();
    (window as unknown as Record<string, unknown>).MC_OPEN_COMPS = spy;
    const subject = { lat: 36.00, lon: -111.00 };

    const btn = renderBubble(compMessage({ comp_ids: [100000001, 100000002], comp_subject: subject }));
    const ev = new MouseEvent("click", { bubbles: true, cancelable: true });
    fireEvent(btn, ev);

    expect(spy).toHaveBeenCalledWith([100000001, 100000002], subject);
    expect(ev.defaultPrevented).toBe(true);  // the href must not also fire
  });

  it("falls back to the link when the portal has not shipped the function", () => {
    const btn = renderBubble(compMessage({ comp_ids: [1, 2] }));
    const ev = new MouseEvent("click", { bubbles: true, cancelable: true });
    fireEvent(btn, ev);
    expect(ev.defaultPrevented).toBe(false);  // normal navigation
    expect(btn.getAttribute("href")).toBe(MAP_URL);
  });

  it("falls back when there are no ids to send", () => {
    (window as unknown as Record<string, unknown>).MC_OPEN_COMPS = vi.fn();
    const btn = renderBubble(compMessage({ comp_ids: [] }));
    const ev = new MouseEvent("click", { bubbles: true, cancelable: true });
    fireEvent(btn, ev);
    expect(ev.defaultPrevented).toBe(false);
  });

  it("subject is optional — comps alone still hand off", () => {
    const spy = vi.fn();
    (window as unknown as Record<string, unknown>).MC_OPEN_COMPS = spy;
    const btn = renderBubble(compMessage({ comp_ids: [7] }));
    fireEvent(btn, new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(spy).toHaveBeenCalledWith([7], undefined);
  });

  it("a throwing portal function does not leave the button dead", () => {
    (window as unknown as Record<string, unknown>).MC_OPEN_COMPS = () => {
      throw new Error("portal blew up");
    };
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    const btn = renderBubble(compMessage({ comp_ids: [7] }));
    fireEvent(btn, new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(openSpy).toHaveBeenCalledWith(MAP_URL, "_blank", "noopener,noreferrer");
    openSpy.mockRestore();
  });
});
