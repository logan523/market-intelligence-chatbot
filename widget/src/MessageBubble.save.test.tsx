/**
 * the stakeholder 7/20 #3 — after clicking Save the UI was silent about what happened (and a
 * disabled-button cursor read as a perpetual spinner). This asserts the post-save
 * confirmation renders and names where the view went. jsdom + RTL.
 */
import { describe, it, expect, vi, afterEach } from "vitest";
import React from "react";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";

vi.mock("./ChartRenderer", () => ({ ChartRenderer: () => null }));
vi.mock("./api/csv", () => ({ downloadCsv: vi.fn() }));
vi.mock("./api/history", () => ({ submitMessageFeedback: vi.fn() }));

afterEach(cleanup);

import { MessageBubble } from "./MessageBubble";

const savable = {
  id: "m1",
  role: "assistant" as const,
  status: "done" as const,
  content: "| County | DOM |\n|---|---|\n| Coffee, GA | 76 |",
  query: { query_id: "abc123", table_kind: "aggregate" },
};

describe("MessageBubble — Save confirmation (the stakeholder 7/20 #3)", () => {
  it("confirms the save and says where it went", async () => {
    const onSave = vi.fn().mockResolvedValue({ ok: true });
    render(React.createElement(MessageBubble, { message: savable as never, onSave }));

    const saveBtn = screen.getByRole("button", { name: /Save this chart or table/i });
    expect(saveBtn.textContent).toContain("Save");
    // No confirmation before the click.
    expect(document.querySelector(".mc-msg-save-confirm")).toBeNull();

    fireEvent.click(saveBtn);

    // After the save resolves: the button flips to "Saved ✓" AND the confirmation
    // appears, answering the stakeholder's "what happens after Save?".
    await waitFor(() => expect(screen.getByText(/Saved ✓/)).toBeTruthy());
    expect(onSave).toHaveBeenCalledWith("abc123", expect.any(String));
    expect(screen.getByText(/find it in History/i)).toBeTruthy();
  });

  it("shows no confirmation when the save is not available", () => {
    render(React.createElement(MessageBubble, { message: savable as never }));
    expect(document.querySelector(".mc-msg-save-confirm")).toBeNull();
  });

  it("shows the error and NO confirmation when the save fails (retryable)", async () => {
    const onSave = vi.fn().mockResolvedValue({ ok: false, error: "Couldn't save this view." });
    render(React.createElement(MessageBubble, { message: savable as never, onSave }));
    const saveBtn = screen.getByRole("button", { name: /Save this chart or table/i });
    fireEvent.click(saveBtn);
    await waitFor(() => expect(screen.getByText(/Couldn't save this view/)).toBeTruthy());
    // No success confirmation, and the button returns to the idle "Save" (retryable).
    expect(document.querySelector(".mc-msg-save-confirm")).toBeNull();
    expect(
      screen.getByRole("button", { name: /Save this chart or table/i }).textContent,
    ).toContain("Save");
  });
});
