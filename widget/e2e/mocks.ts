import type { Page, Route } from "@playwright/test";

/**
 * Backend mocks for the widget E2E (WS4, 7/6). No live ES/Anthropic — every
 * network call the widget makes is fulfilled deterministically here.
 *
 * SSE shape mirrors the real parser (src/api/chat.ts): the client splits the
 * body on "\n\n" and JSON-parses each `data: {...}` block into {type, content}.
 */
export function sse(events: Array<{ type: string; content: string }>): string {
  return events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
}

export interface ChatMock {
  /** The last POST body the widget sent to /chat/stream ({message, session_id}). */
  lastRequest: { message?: string; session_id?: string } | null;
}

export async function mockChat(
  page: Page,
  reply: string,
  opts: {
    followups?: string[];
    // B1/B4 (7/10) — rail-budget spec inputs
    refinements?: Array<{ label: string; refine: Record<string, unknown> }>;
    metadata?: Record<string, unknown>;
  } = {},
): Promise<ChatMock> {
  const mock: ChatMock = { lastRequest: null };
  await page.route("**/chat/stream", async (route: Route) => {
    try {
      mock.lastRequest = route.request().postDataJSON();
    } catch {
      mock.lastRequest = null;
    }
    const events: Array<{ type: string; content: string }> = [
      { type: "thinking", content: "" },
      { type: "querying", content: "" },
    ];
    if (opts.metadata) {
      events.push({ type: "metadata", content: JSON.stringify(opts.metadata) });
    }
    // Token-stream the reply in chunks so the message grows like production.
    for (const chunk of reply.match(/[\s\S]{1,48}/g) || [reply]) {
      events.push({ type: "token", content: chunk });
    }
    events.push({ type: "message", content: reply });
    if (opts.refinements) {
      events.push({ type: "refinements", content: JSON.stringify(opts.refinements) });
    }
    if (opts.followups) {
      events.push({ type: "followups", content: JSON.stringify(opts.followups) });
    }
    events.push({ type: "done", content: "" });
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: sse(events),
    });
  });
  return mock;
}

/**
 * History endpoints. `conversations` is the list payload; `details` maps an id
 * to its full ConversationDetail (with session_id + messages).
 */
export async function mockHistory(
  page: Page,
  conversations: Array<Record<string, unknown>>,
  details: Record<string, Record<string, unknown>> = {},
): Promise<void> {
  await page.route("**/presets", (route: Route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
  );
  await page.route("**/history/conversations**", (route: Route) => {
    const u = new URL(route.request().url());
    const path = u.pathname;
    if (path.endsWith("/new")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ session_id: "new-session-xyz" }),
      });
    }
    const m = path.match(/\/history\/conversations\/(.+)$/);
    if (m) {
      const id = decodeURIComponent(m[1]);
      const detail =
        details[id] || { id, session_id: `sess-${id}`, title: `Conv ${id}`, messages: [] };
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(detail),
      });
    }
    // Collection list — honor limit/offset so the grow-the-window "Load more"
    // pagination (useHistory: length + PAGE_SIZE) is faithfully exercised.
    const limit = parseInt(u.searchParams.get("limit") || "1000", 10);
    const offset = parseInt(u.searchParams.get("offset") || "0", 10);
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(conversations.slice(offset, offset + limit)),
    });
  });
}

/**
 * Open the widget: the app renders a floating launcher (`.mc-fab`, aria-label
 * "Open chat") and only mounts the ChatPanel (with `.mc-input`) once clicked.
 * Call after page.goto (and after the mocks are registered).
 */
export async function openWidget(page: Page): Promise<void> {
  await page.locator(".mc-fab").click();
  await page.locator(".mc-input").waitFor({ state: "visible", timeout: 15_000 });
}

/** A list of N conversation summaries (for the "Load more past 20" test). */
export function makeConversations(n: number): Array<Record<string, unknown>> {
  return Array.from({ length: n }, (_, i) => ({
    id: `c${i + 1}`,
    title: `Conversation ${i + 1}`,
    message_count: 2,
    started_at: `2026-07-0${(i % 9) + 1}T10:00:00Z`,
    ended_at: `2026-07-0${(i % 9) + 1}T10:05:00Z`,
  }));
}
