import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { streamChat } from "./chat";

// WS3-L2 (7/9) — confirm the welcome-chip intent hint lands in the POST body.
// Minimal SSE Response mock: yields one terminal "done" frame, then closes.
function _mockDoneResponse(): Response {
  const enc = new TextEncoder();
  let sent = false;
  return {
    ok: true,
    status: 200,
    body: {
      getReader: () => ({
        read: async () =>
          sent
            ? { done: true, value: undefined }
            : ((sent = true), { done: false, value: enc.encode('data: {"type":"done"}\n\n') }),
      }),
    },
  } as unknown as Response;
}

async function drain(gen: AsyncGenerator<unknown>): Promise<void> {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  for await (const _ of gen) { /* consume the stream */ }
}

function _mock401(): Response {
  return { ok: false, status: 401, body: null } as unknown as Response;
}

async function collect(gen: AsyncGenerator<unknown>): Promise<unknown[]> {
  const out: unknown[] = [];
  for await (const ev of gen) out.push(ev);
  return out;
}

describe("streamChat — R3 401 retry-once-iff-token-changed", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn(async () => _mock401());
    vi.stubGlobal("fetch", fetchMock);
    (window as unknown as Record<string, unknown>).MarketChatbot = { jwt: "stale-token" };
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    delete (window as unknown as Record<string, unknown>).MarketChatbot;
  });

  it("401 with unchanged token → single fetch, terminal error tagged auth_expired", async () => {
    const events = (await collect(streamChat("hi", "s1"))) as Array<{
      type: string;
      code?: string;
    }>;
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(events).toHaveLength(1);
    expect(events[0].type).toBe("error");
    expect(events[0].code).toBe("auth_expired");
  });

  it("dispatches mc:auth-expired on 401", async () => {
    const listener = vi.fn();
    window.addEventListener("mc:auth-expired", listener);
    await collect(streamChat("hi", "s1"));
    expect(listener).toHaveBeenCalledTimes(1);
    window.removeEventListener("mc:auth-expired", listener);
  });

  it("401 then host swaps the JWT (via mc:auth-expired listener) → retries ONCE with the new token and succeeds", async () => {
    // Simulate the host page synchronously re-localizing on the event —
    // the MC_CHATBOT_UPDATE_JWT contract.
    const swap = () => {
      (window as unknown as { MarketChatbot: { jwt: string } }).MarketChatbot.jwt =
        "fresh-token";
    };
    window.addEventListener("mc:auth-expired", swap);
    fetchMock
      .mockImplementationOnce(async () => _mock401())
      .mockImplementationOnce(async () => _mockDoneResponse());
    const events = (await collect(streamChat("hi", "s1"))) as Array<{ type: string }>;
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const headers = (fetchMock.mock.calls[1][1] as RequestInit).headers as Record<string, string>;
    expect(headers["Authorization"]).toBe("Bearer fresh-token");
    expect(events.some((e) => e.type === "done")).toBe(true);
    window.removeEventListener("mc:auth-expired", swap);
  });

  it("401 twice even with a changed token → terminal error after exactly 2 fetches", async () => {
    const swap = () => {
      (window as unknown as { MarketChatbot: { jwt: string } }).MarketChatbot.jwt =
        "fresh-token";
    };
    window.addEventListener("mc:auth-expired", swap);
    const events = (await collect(streamChat("hi", "s1"))) as Array<{
      type: string;
      code?: string;
    }>;
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(events[0].code).toBe("auth_expired");
    window.removeEventListener("mc:auth-expired", swap);
  });
});

describe("streamChat — WS3-L2 chip_intent threading", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn(async () => _mockDoneResponse());
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("includes chip_intent in the POST body when provided", async () => {
    await drain(streamChat("Market snapshot for: Fulton GA", "sess-1", undefined, "answerable"));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
    expect(body.chip_intent).toBe("answerable");
    expect(body.message).toBe("Market snapshot for: Fulton GA");
    expect(body.session_id).toBe("sess-1");
  });

  it("omits chip_intent when not provided", async () => {
    await drain(streamChat("hello", "sess-2"));
    const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
    expect(body.chip_intent).toBeUndefined();
  });
});
