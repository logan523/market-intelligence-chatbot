/**
 * The wait is the product (8/3).
 *
 * Average prod latency is 18.8s and the first token lands around 9-10s. The
 * backend fires "querying" BEFORE DSL generation begins, so the label froze on
 * "Searching market data..." through DSL gen + ES + formatter startup — the
 * longest stretch of the wait carried the least evidence anything was moving.
 *
 * The server watchdog that would say something only fires after 30s of
 * silence, so on a typical turn it never fires at all. These local notes fill
 * exactly the turns the watchdog will never reach, and a real watchdog note
 * always outranks them.
 *
 * This component had zero test coverage before this file.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { render, screen, act, cleanup } from "@testing-library/react";

import { TypingIndicator } from "./TypingIndicator";

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  cleanup();
});

describe("TypingIndicator", () => {
  it("shows the stage label immediately", () => {
    render(<TypingIndicator status="querying" />);
    expect(screen.getByText("Searching market data...")).toBeTruthy();
  });

  it("reassures once the wait passes 7s", () => {
    render(<TypingIndicator status="querying" />);
    expect(screen.queryByText("Still pulling records...")).toBeNull();

    act(() => {
      vi.advanceTimersByTime(7000);
    });
    expect(screen.getByText("Still pulling records...")).toBeTruthy();
  });

  it("escalates again past 14s", () => {
    render(<TypingIndicator status="querying" />);
    act(() => {
      vi.advanceTimersByTime(14000);
    });
    expect(
      screen.getByText("Larger search than usual — still going...")
    ).toBeTruthy();
  });

  it("a real watchdog note outranks the local note", () => {
    // The server knows more than a timer does. If it speaks, it wins.
    render(<TypingIndicator status="querying" note="Still working on it..." />);
    act(() => {
      vi.advanceTimersByTime(20000);
    });
    expect(screen.getByText("Still working on it...")).toBeTruthy();
    expect(screen.queryByText("Still pulling records...")).toBeNull();
  });

  it("announces itself to assistive tech", () => {
    // Nothing in the widget had aria-live before this. A screen-reader user
    // got no signal at all that a 19-second wait was underway.
    const { container } = render(<TypingIndicator status="thinking" />);
    const live = container.querySelector('[role="status"]');
    expect(live).toBeTruthy();
    expect(live?.getAttribute("aria-live")).toBe("polite");
  });

  it("hides the decorative dots from assistive tech", () => {
    const { container } = render(<TypingIndicator status="thinking" />);
    expect(
      container.querySelector('.mc-typing-dots[aria-hidden="true"]')
    ).toBeTruthy();
  });

  it("clears its timers on unmount", () => {
    // A timer firing into an unmounted tree is a React warning at best and a
    // stale-note leak into the next turn at worst.
    const spy = vi.spyOn(globalThis, "clearTimeout");
    const { unmount } = render(<TypingIndicator status="querying" />);
    unmount();
    expect(spy).toHaveBeenCalled();
    spy.mockRestore();
  });
});
