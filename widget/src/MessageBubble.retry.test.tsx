/**
 * Failed answers must offer a way forward (8/3).
 *
 * Before this, the only recovery control anywhere in the widget was a
 * "Reload page" button, and it was gated on `authExpired`. Every other
 * failure — network drop, 5xx, 429, aborted watchdog — rendered as plain
 * text with no control at all, so the only way forward was to retype the
 * question. A grep for onRetry / "Try again" / resend returned nothing.
 *
 * The error copy was already good ("Our server is having a moment. Please
 * try again in a few seconds."). It just invited an action the UI never
 * offered.
 */
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";

vi.mock("./ChartRenderer", () => ({ ChartRenderer: () => null }));
vi.mock("./api/csv", () => ({ downloadCsv: vi.fn() }));
vi.mock("./api/history", () => ({ submitMessageFeedback: vi.fn() }));

import { MessageBubble } from "./MessageBubble";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const errorMsg = (over: Record<string, unknown> = {}) =>
  ({
    id: "m1",
    role: "assistant",
    content: "Our server is having a moment. Please try again in a few seconds.",
    status: "error",
    ...over,
  }) as never;

describe("MessageBubble retry", () => {
  it("offers Try again on a non-auth error", () => {
    const onRetry = vi.fn();
    render(<MessageBubble message={errorMsg()} onRetry={onRetry} />);

    fireEvent.click(screen.getByText("Try again"));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("does not offer Try again on an auth error", () => {
    // authExpired has its own, better recovery: a reload re-localizes the JWT.
    // Two competing buttons would be worse than one correct one.
    const onRetry = vi.fn();
    render(
      <MessageBubble
        message={errorMsg({ authExpired: true })}
        onRetry={onRetry}
      />
    );

    expect(screen.queryByText("Try again")).toBeNull();
    expect(screen.getByText("Reload page")).toBeTruthy();
  });

  it("renders nothing extra when no handler is supplied", () => {
    // Optional prop — every pre-existing call site must keep its behaviour.
    render(<MessageBubble message={errorMsg()} />);
    expect(screen.queryByText("Try again")).toBeNull();
  });

  it("does not offer Try again on a successful answer", () => {
    const onRetry = vi.fn();
    render(
      <MessageBubble
        message={errorMsg({ status: "done", content: "Median is $4,200." })}
        onRetry={onRetry}
      />
    );
    expect(screen.queryByText("Try again")).toBeNull();
  });

  it("disables the button while another turn is in flight", () => {
    const onRetry = vi.fn();
    render(
      <MessageBubble message={errorMsg()} onRetry={onRetry} retryDisabled />
    );

    const btn = screen.getByText("Try again") as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    fireEvent.click(btn);
    expect(onRetry).not.toHaveBeenCalled();
  });
});

describe("MessageBubble retry — errors that cannot be retried", () => {
  // 8/3, adversarial review. The rate limit, a rejected input and the 24h
  // budget cap all failed identically on an immediate retry, yet the button
  // rendered on all three. That contradicted a rule this codebase already
  // states in api/chat.ts: "401/429/400/422 are NOT [retryable] — retrying
  // those amplifies the problem". ChatPanel now withholds the handler when
  // the message is flagged, so the button cannot appear.

  it("renders nothing when no handler is supplied for a flagged error", () => {
    // ChatPanel expresses "not retryable" by passing no onRetry at all.
    render(<MessageBubble message={errorMsg({ notRetryable: true })} />);
    expect(screen.queryByText("Try again")).toBeNull();
  });

  it("still offers retry on an ordinary transient failure", () => {
    // The reason the button exists — a 5xx blip must stay recoverable.
    const onRetry = vi.fn();
    render(<MessageBubble message={errorMsg()} onRetry={onRetry} />);
    expect(screen.getByText("Try again")).toBeTruthy();
  });
});
