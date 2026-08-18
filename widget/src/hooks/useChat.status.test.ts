import { describe, it, expect } from "vitest";
import { handleEvent, type Message } from "./useChat";
import type { SSEEvent } from "../api/chat";

// R1 (7/9) — the watchdog `status` SSE event must RENDER (progressNote) and be
// cleared by the next real event. Pre-R1 the case was a deliberate no-op, so a
// 30s+ turn looked hung. Drive the pure handleEvent mapper directly.

function drive(events: SSEEvent[]): { msg: Partial<Message>; content: string } {
  let msg: Partial<Message> = {};
  let content = "";
  let charts: never[] = [];
  for (const ev of events) {
    handleEvent(ev, content, charts, (partial, newContent) => {
      msg = { ...msg, ...partial };
      content = newContent;
    });
  }
  return { msg, content };
}

const status = (content: string): SSEEvent => ({ type: "status", content });

describe("handleEvent — R1 watchdog status rendering", () => {
  it("status event sets progressNote", () => {
    const { msg } = drive([status("Still working on this one — hang tight…")]);
    expect(msg.progressNote).toBe("Still working on this one — hang tight…");
  });

  it.each(["token", "message", "clarify", "error"] as const)(
    "%s clears the note",
    (type) => {
      const { msg } = drive([status("working…"), { type, content: "hello" }]);
      expect(msg.progressNote).toBeUndefined();
    }
  );

  it("done clears the note", () => {
    const { msg } = drive([status("working…"), { type: "done", content: "" }]);
    expect(msg.progressNote).toBeUndefined();
  });

  it("status → token sequence ends cleared with content streaming", () => {
    const { msg, content } = drive([
      { type: "thinking", content: "" },
      status("Still working…"),
      { type: "token", content: "Marion County" },
    ]);
    expect(msg.progressNote).toBeUndefined();
    expect(msg.status).toBe("streaming");
    expect(content).toBe("Marion County");
  });

  it("mid-stream status (after tokens) sets the note without touching content", () => {
    const { msg, content } = drive([
      { type: "token", content: "partial " },
      status("larger query — hang tight…"),
    ]);
    expect(msg.progressNote).toBe("larger query — hang tight…");
    expect(content).toBe("partial ");
  });

  it("multiple status events: last write wins", () => {
    const { msg } = drive([status("first…"), status("second…")]);
    expect(msg.progressNote).toBe("second…");
  });

  it("empty status content is a no-op", () => {
    const { msg } = drive([status("")]);
    expect(msg.progressNote).toBeUndefined();
  });
});

// ---------------------------------------------------------------------------
// 8/3, adversarial review — an error the user cannot clear by pressing a
// button must not be handed one.
//
// The 20/min rate limit, a rejected input and the 24h budget cap all yield a
// terminal error and all fail identically on an immediate retry. The first
// version of the retry button rendered on every one of them, directly
// contradicting a rule this codebase already states in api/chat.ts: "401/429/
// 400/422 are NOT [retryable] — retrying those amplifies the problem."
//
// The mapping is what matters, so it is tested here rather than through the
// button: ChatPanel withholds the handler when `notRetryable` is set, and a
// component test of that prop would only prove a pass-through.
// ---------------------------------------------------------------------------

describe("handleEvent — non-retryable error codes", () => {
  it.each([
    "rate_limited",     // backend: 20/min sliding window
    "invalid_input",    // backend: too_long / gibberish / injection
    "budget_exhausted", // backend: rolling 24h cost cap
    "not_retryable",    // streamChat: any status RETRYABLE_STATUSES excludes
  ])("%s flags the message notRetryable", (code) => {
    const { msg } = drive([{ type: "error", content: "nope", code } as SSEEvent]);
    expect(msg.status).toBe("error");
    expect(msg.notRetryable).toBe(true);
  });

  it("a transient error stays retryable", () => {
    // The 5xx blip is the entire reason the button exists — default must be
    // retryable, not the other way round.
    const { msg } = drive([
      { type: "error", content: "Our server is having a moment." } as SSEEvent,
    ]);
    expect(msg.status).toBe("error");
    expect(msg.notRetryable).toBeUndefined();
  });

  it("auth_expired keeps its own CTA and is not conflated with retry", () => {
    const { msg } = drive([
      { type: "error", content: "Session expired.", code: "auth_expired" } as SSEEvent,
    ]);
    expect(msg.authExpired).toBe(true);
    expect(msg.notRetryable).toBeUndefined();
  });

  it("an unknown code does not silently suppress the button", () => {
    // Fail open: a code we have not classified should still offer recovery.
    const { msg } = drive([
      { type: "error", content: "?", code: "something_new" } as SSEEvent,
    ]);
    expect(msg.notRetryable).toBeUndefined();
  });
});
