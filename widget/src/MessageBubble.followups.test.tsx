/**
 * the stakeholder #4 — message-level follow-up chips. Renders a chip per suggestion under a
 * completed answer; tapping one calls onFollowup (wired to sendMessage in
 * ChatPanel). jsdom + RTL (WS5 infra).
 */
import { describe, it, expect, vi, afterEach } from "vitest";
import React from "react";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";

vi.mock("./ChartRenderer", () => ({ ChartRenderer: () => null }));
vi.mock("./api/csv", () => ({ downloadCsv: vi.fn() }));
vi.mock("./api/history", () => ({ submitMessageFeedback: vi.fn() }));

afterEach(cleanup);  // RTL doesn't auto-clean here — unmount between tests

import { MessageBubble } from "./MessageBubble";

const base = {
  id: "m1", role: "assistant" as const, status: "done" as const,
  content: "Here are the results.",
};

describe("MessageBubble — follow-up chips (the stakeholder #4)", () => {
  it("renders a chip per follow-up and sends it on click", () => {
    const onFollowup = vi.fn();
    render(
      React.createElement(MessageBubble, {
        message: { ...base, followups: ["Which are 100% dry?", "Show all of Georgia"] } as never,
        onFollowup,
      }),
    );
    const chip = screen.getByRole("button", { name: /Ask a follow-up: Which are 100% dry\?/i });
    expect(chip).toBeTruthy();
    expect(screen.getByText("Show all of Georgia")).toBeTruthy();
    fireEvent.click(chip);
    expect(onFollowup).toHaveBeenCalledWith("Which are 100% dry?");
    expect(onFollowup).toHaveBeenCalledTimes(1);
  });

  it("renders no chips when the answer has no follow-ups", () => {
    render(React.createElement(MessageBubble, { message: base as never, onFollowup: vi.fn() }));
    expect(document.querySelector(".mc-followups")).toBeNull();
  });

  it("renders no chips while still streaming (only on a complete answer)", () => {
    render(
      React.createElement(MessageBubble, {
        message: { ...base, status: "streaming", followups: ["x"] } as never,
        onFollowup: vi.fn(),
      }),
    );
    expect(document.querySelector(".mc-followups")).toBeNull();
  });

  it("renders no chips on an error turn", () => {
    render(
      React.createElement(MessageBubble, {
        message: { ...base, status: "error", followups: ["x"] } as never,
        onFollowup: vi.fn(),
      }),
    );
    expect(document.querySelector(".mc-followups")).toBeNull();
  });
});
