import { authInit, getBackendUrl } from "./_auth";

// Thin passthrough to the shared helper. Accepts optional extra headers so
// POST callers can include Content-Type alongside the Authorization + cookie
// wiring. Phase 7D: now attaches `Authorization: Bearer <jwt>` when the WP
// plugin emits one via `window.MarketChatbot.jwt`.
function fetchOpts(extraHeaders: Record<string, string> = {}): RequestInit {
  return authInit(extraHeaders);
}

export interface ConversationSummary {
  id: string;
  title: string;
  message_count: number;
  started_at: string | null;
  ended_at: string | null;
}

// Phase 14.8.4 (5/7) — re-export QueryMetadata as the canonical shape
// for both the live SSE metadata event and the persisted DB column.
// Both surfaces emit/store the exact same dict.
import type { QueryMetadata } from "../hooks/useChat";
import type { ChartConfig } from "../ChartRenderer";

export interface ConversationDetail {
  id: string;
  // the stakeholder 6/29 — the conversation's OWN session_id. The widget adopts it on load
  // so continuing the chat appends to THIS conversation, not the current one
  // (the "history merges chats" bug). Optional for legacy API responses.
  session_id?: string;
  title: string;
  message_count: number;
  started_at: string | null;
  ended_at: string | null;
  messages: {
    id: string;
    role: "user" | "assistant";
    content: string;
    intent: string | null;
    latency_ms: number | null;
    created_at: string | null;
    // Phase 14.8.4 (5/7) — null on legacy rows, user messages, and
    // non-table assistant turns. Non-null when the assistant turn
    // produced a table that supports row-actions.
    query_metadata: QueryMetadata | null;
    // Phase 40 (5/19, a reviewer Bug B) — persisted chart specs. Null on
    // legacy rows and turns that produced no chart. Non-null when the
    // assistant turn emitted one or more Chart.js configs; widget
    // restores them on history reload so the chart re-renders.
    charts: ChartConfig[] | null;
  }[];
}

// Phase 45i (5/24, a reviewer issue #7) — discriminated result so the UI
// can tell "no conversations yet" (legitimately empty list) from
// "your token expired" (401) and "network blew up" (catch branch).
// Pre-45i the function swallowed every failure into `[]`, which the
// panel rendered as the empty-state copy. a reviewer logged in with a stale
// token and saw "No conversations yet" instead of "Your session
// expired" — silent auth failure.
//
// Sentinel pattern mirrors csv.ts:96 / chat.ts:37 / expand.ts:68
// (Phase 14b.6b) so the copy is consistent across surfaces.
export type ConversationsResult =
  | { ok: true; conversations: ConversationSummary[] }
  | { ok: false; error: "unauthorized" | "network" };

export async function fetchConversations(
  limit = 20,
  offset = 0
): Promise<ConversationsResult> {
  try {
    const res = await fetch(
      `${getBackendUrl()}/history/conversations?limit=${limit}&offset=${offset}`,
      fetchOpts()
    );
    if (res.status === 401) {
      return { ok: false, error: "unauthorized" };
    }
    if (!res.ok) {
      return { ok: false, error: "network" };
    }
    const conversations = (await res.json()) as ConversationSummary[];
    return { ok: true, conversations };
  } catch {
    return { ok: false, error: "network" };
  }
}

export async function fetchConversation(
  id: string
): Promise<ConversationDetail | null> {
  try {
    const res = await fetch(
      `${getBackendUrl()}/history/conversations/${id}`,
      fetchOpts()
    );
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function deleteConversation(id: string): Promise<boolean> {
  try {
    const res = await fetch(
      `${getBackendUrl()}/history/conversations/${id}`,
      { method: "DELETE", ...fetchOpts() }
    );
    return res.ok;
  } catch {
    return false;
  }
}

export async function createNewConversation(): Promise<string | null> {
  try {
    const res = await fetch(
      `${getBackendUrl()}/history/conversations/new`,
      { method: "POST", ...fetchOpts() }
    );
    if (!res.ok) return null;
    const data = await res.json();
    return data.session_id ?? null;
  } catch {
    return null;
  }
}

export async function submitMessageFeedback(
  messageId: string,
  isPositive: boolean
): Promise<boolean> {
  try {
    const res = await fetch(
      `${getBackendUrl()}/history/messages/${messageId}/feedback`,
      {
        method: "POST",
        ...fetchOpts({ "Content-Type": "application/json" }),
        body: JSON.stringify({ is_positive: isPositive }),
      }
    );
    return res.ok;
  } catch {
    return false;
  }
}

export async function submitConversationFeedback(
  conversationId: string,
  rating: number,
  comment?: string
): Promise<boolean> {
  try {
    const res = await fetch(
      `${getBackendUrl()}/history/conversations/${conversationId}/feedback`,
      {
        method: "POST",
        ...fetchOpts({ "Content-Type": "application/json" }),
        body: JSON.stringify({ rating, comment: comment ?? null }),
      }
    );
    return res.ok;
  } catch {
    return false;
  }
}

// Phase 5B Commit 2: resolve widget session_id → DB conversation_id
export async function resolveSessionConversationId(
  sessionId: string
): Promise<string | null> {
  try {
    const res = await fetch(
      `${getBackendUrl()}/history/sessions/${sessionId}/conversation-id`,
      fetchOpts()
    );
    if (!res.ok) return null;
    const data = await res.json();
    return (data.conversation_id as string) ?? null;
  } catch {
    return null;
  }
}

// Phase 5B Commit 2: 3-bullet farewell summary card
export interface SessionSummary {
  explored: string[];
  top_picks: string[];
  next_steps: string[];
  generated_at?: string;
}

export async function summarizeConversation(
  conversationId: string
): Promise<SessionSummary | null> {
  try {
    const res = await fetch(
      `${getBackendUrl()}/history/conversations/${conversationId}/summarize`,
      { method: "POST", ...fetchOpts() }
    );
    if (!res.ok) return null;
    const data = await res.json();
    return (data.summary as SessionSummary) ?? null;
  } catch {
    return null;
  }
}
