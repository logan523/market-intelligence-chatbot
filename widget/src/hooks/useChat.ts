import { useState, useCallback, useEffect, useRef } from "react";
import { streamChat, SSEEvent } from "../api/chat";
import { getChatbotConfig } from "../api/_auth";
import type { ContextParcel } from "../api/_auth";
import { expandRows } from "../api/expand";
import type { ChartConfig } from "../ChartRenderer";

// Phase 14b.1 (5/5) — table-shape + eligibility metadata captured from
// the server's first `metadata` SSE event. `MessageBubble.tsx` (Phase
// 14b.3+) reads `expandable` to decide whether to render the
// "Expand 10 more" / "Download CSV" buttons. `query_id` is the cache
// key the widget passes to `/chat/expand` and `/chat/csv`.
export interface QueryMetadata {
  query_id: string;
  expandable: boolean;
  shown: number;
  total: number | null;
  // Phase 14.8.4 (5/7) — added "cross_index" to match the backend
  // (Phase 14b v2 introduced cross_index expand/CSV; this enum was
  // never widened on the widget side until now).
  // Phase 2.1 #2 (6/1) — added "comp" for comp_search CSV export. The comp
  // turn emits {expandable:true, shown==total, table_kind:"comp"} so the CSV
  // button shows and the Expand button stays hidden (MessageBubble.tsx:277).
  // F4 third surface (6/11) — added "zip_aggregate": the backend has emitted
  // it for zip-keyed tables since Phase 45d; the union lied about the wire.
  table_kind:
    | "property"
    | "aggregate"
    | "zip_aggregate"
    | "cross_index"
    | "comp"
    | "none";
  // Phase 26.J (5/13) — collapse-after-expand support. When the user
  // clicks Expand for the first time, we snapshot the pre-expansion
  // content + shown so the Collapse button can restore them. Absent
  // until expansion happens at least once.
  pre_expand_content?: string;
  pre_expand_shown?: number;
  // Phase 2 (the stakeholder 6/4) — Market Comps deep-link, present on comp turns. Rendered
  // as a "Show on map" button in the action row next to Export CSV.
  map_url?: string;
  // a reviewer spec (7/28) — the portal exposes window.MC_OPEN_COMPS(ids, subject)
  // on the map page. Preferred over map_url: no URL-length ceiling, and the map
  // shows exactly these comps instead of re-deriving a different set from
  // filters (the stakeholder: "22 comps reported, 108 on the map"). map_url stays as the
  // fallback for when the function isn't there.
  comp_ids?: number[];
  comp_subject?: { lat: number; lon: number } | null;
  // W2 (7/9) — the resolved working set for this turn (scope + thresholds the
  // DSL actually enforced). Sparse; absent on pre-W2 turns/history rows.
  // Shape defined in workingSet.ts (ActiveFilters) — kept loose here because
  // the payload is server-versioned and the bar renders defensively.
  active_filters?: Record<string, unknown>;
}

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  status?: "thinking" | "querying" | "streaming" | "done" | "error" | "clarify";
  charts?: ChartConfig[];
  // Phase 14b.1 — server-provided query metadata. Absent on user
  // messages and on assistant messages the server never streamed
  // (e.g. error fallback). Buttons in MessageBubble.tsx render only
  // when this is present AND `expandable` is true.
  query?: QueryMetadata;
  // the stakeholder #4 — server-suggested follow-up prompts, rendered as clickable chips
  // under the answer; tapping one sends it. Absent when the server suggested none.
  followups?: string[];
  // R1 (7/9) — transient watchdog "still working…" note from the `status` SSE
  // event. Rendered on the in-flight turn (TypingIndicator label pre-token, an
  // italic note mid-stream) and cleared by the next real event. Never persisted.
  progressNote?: string;
  // R3 (7/9) — set when a terminal error carries code:"auth_expired" (attached
  // locally by streamChat on a 401). MessageBubble renders a Reload-page CTA.
  authExpired?: boolean;
  // 8/3 — this failure will fail again on an immediate retry (rate limit,
  // rejected input, 24h budget cap, or any status api/chat.ts already treats
  // as non-retryable). Suppresses the "Try again" button.
  notRetryable?: boolean;
  // 8/3 — exactly what produced this turn, so a retry replays it rather than
  // reconstructing it. Chips and drill-down rows carry a chipIntent/extra
  // specifically to BYPASS classification; rebuilding the send from the
  // preceding user bubble's text silently dropped both and re-entered the
  // classifier — the exact gamble those hints exist to prevent.
  sourceSend?: {
    text: string;
    chipIntent?: string;
    extra?: import("../api/chat").SendExtra;
  };
  // W3 (7/9) — refine chips: one-tap tighten suggestions with their machine
  // payloads. Rendered FIRST in the followup rail; a click sends the label
  // text + body.refine (deterministic merge — no LLM interpretation).
  refinements?: RefineChip[];
}

// 8/3 — codes whose errors an immediate retry cannot clear. `not_retryable`
// is attached by streamChat for any status RETRYABLE_STATUSES excludes; the
// other three are tagged by the backend at the point of rejection.
const NON_RETRYABLE_CODES: ReadonlySet<string> = new Set([
  "rate_limited",
  "invalid_input",
  "budget_exhausted",
  "not_retryable",
]);

export interface RefineChip {
  label: string;
  refine: Record<string, unknown>;
}

function generateId(): string {
  return Math.random().toString(36).slice(2, 10);
}

// Phase 7C (Apr 23 2026): spec-compliant v4 UUID polyfill for non-secure contexts.
// `crypto.randomUUID()` is only defined in secure contexts (HTTPS, localhost). On
// HTTP-served pages (Traefik fallback, staging-without-TLS, embeds on older WP
// sites), accessing `crypto.randomUUID` throws TypeError and the session-id never
// gets generated. This polyfill produces a valid v4 UUID using Math.random as a
// fallback. Not cryptographically secure, but a session-id doesn't need to be.
function _v4UuidPolyfill(): string {
  // Per RFC 4122 §4.4: set version (4) in high nibble of byte 6, and variant
  // (10xx) in high bits of byte 8. Produces strings like
  // "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

function _safeRandomUUID(): string {
  // Optional-chain + polyfill. a reviewer's Apr 22 PR #7 review called this out
  // explicitly — calling `crypto.randomUUID()` directly throws on HTTP.
  try {
    return crypto.randomUUID?.() ?? _v4UuidPolyfill();
  } catch {
    return _v4UuidPolyfill();
  }
}

// Phase 7B (Apr 21 2026): the stakeholder reported "chat history keeps getting deleted" on
// the 4.20 pt 2 PDF. Root cause was `sessionStorage` — it clears on tab close.
// New persistence model:
//   - session-id in `localStorage` (persists across tab close + browser restart)
//   - rolling 30-day TTL via paired timestamp key; reset on every use
//   - read-then-write on every access so inactive sessions expire gracefully
//   - legacy `sessionStorage` key migrated to `localStorage` on first read
//     so existing users don't lose their current session when this ships
const SESSION_KEY = "mc-chat-session-v2";
const SESSION_TS_KEY = "mc-chat-session-ts";
const SESSION_TTL_MS = 30 * 24 * 60 * 60 * 1000; // 30 days

function getOrCreateSessionId(): string {
  try {
    // Read new-key first
    let id = localStorage.getItem(SESSION_KEY);
    const tsStr = localStorage.getItem(SESSION_TS_KEY);
    const now = Date.now();

    // Expiry check: rolling 30-day window from last touch.
    if (id && tsStr) {
      const ts = parseInt(tsStr, 10);
      if (!Number.isNaN(ts) && now - ts > SESSION_TTL_MS) {
        id = null; // stale, mint a fresh one
      }
    }

    // Migration path: one-time pull from old sessionStorage key if new slot is empty.
    if (!id) {
      const legacy = sessionStorage.getItem("mc-chat-session");
      if (legacy) {
        id = legacy;
      }
    }

    if (!id) {
      id = _safeRandomUUID();
    }

    // Touch TTL on every read (rolling window)
    localStorage.setItem(SESSION_KEY, id);
    localStorage.setItem(SESSION_TS_KEY, String(now));
    return id;
  } catch {
    // localStorage unavailable (private mode, quota exceeded, etc.) —
    // fall back to an in-memory UUID that lives for this tab only.
    // Phase 7C: use the polyfill-safe helper in case crypto.randomUUID is
    // unavailable (HTTP context + localStorage quota exhausted combined).
    return _safeRandomUUID();
  }
}

function persistSessionId(id: string): void {
  try {
    localStorage.setItem(SESSION_KEY, id);
    localStorage.setItem(SESSION_TS_KEY, String(Date.now()));
  } catch {
    // silently ignore quota / private-mode errors
  }
}

export function useChat() {
  const [messages, setMessages] = useState<Message[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [sessionId, setSessionId] = useState<string>(getOrCreateSessionId);

  // Phase 2 (5/27) — map context parcel: send the selected parcel on the
  // first message of each session. Reset when the map updates the parcel
  // (MC_CHATBOT_UPDATE_CONTEXT fires "mc:context-updated") or when the
  // user starts a new chat session.
  const contextParcelSentRef = useRef(false);

  useEffect(() => {
    const handler = () => { contextParcelSentRef.current = false; };
    window.addEventListener("mc:context-updated", handler);
    return () => window.removeEventListener("mc:context-updated", handler);
  }, []);

  /** Load a past conversation's messages into the chat view.
   *
   * Phase 14.8.4 (5/7) — accepts optional `query_metadata` per message
   * so the widget can restore Expand/Export buttons on historic chats.
   * the stakeholder flagged 5/7: "when you come back to history of old chat it
   * doesn't show them." The metadata was already persisted by
   * pipeline.save_turn → DB; loadConversation now hydrates it back
   * onto each Message.query field. The cache-miss path on /chat/expand
   * + /chat/csv re-executes the persisted DSL when the dsl_cache TTL
   * has expired (1hr) so the buttons actually work, not just render.
   */
  const loadConversation = useCallback(
    (
      conversationMessages: {
        id: string;
        role: "user" | "assistant";
        content: string;
        query_metadata?: QueryMetadata | null;
        // Phase 40 (5/19, a reviewer Bug B) — chart specs persisted on the
        // server. When present, MessageBubble re-renders ChartRenderer
        // on history restore instead of showing stranded marker text.
        charts?: ChartConfig[] | null;
      }[],
      newSessionId: string,
    ) => {
      setSessionId(newSessionId);
      // Phase 7B: persist via localStorage + TTL (was sessionStorage)
      persistSessionId(newSessionId);
      setMessages(
        conversationMessages.map((m) => {
          const hasCharts = Array.isArray(m.charts) && m.charts.length > 0;
          // Phase 40 honest-audit (5/19) — when the assistant turn has
          // chart specs to re-render, strip the [Assistant rendered ...
          // chart titled ...] marker lines from the prose. Pipeline
          // appends those markers to `content` on save for AI awareness
          // across turns (see _chart_to_marker in pipeline.py), but
          // they should not appear in the user-facing rendered text
          // when the chart canvas itself is being re-drawn — otherwise
          // the user sees both the marker AND the chart.
          let content = m.content;
          if (hasCharts && content) {
            content = content.replace(
              /\[Assistant rendered [a-zA-Z]+ chart titled '[^']*'[^\]]*\]\s*\n?/g,
              "",
            ).trimEnd();
          }
          return {
            id: m.id,
            role: m.role,
            content,
            status: "done" as const,
            // Phase 14.8.4 — null on user msgs + legacy rows + non-table
            // assistant turns. Non-null when the assistant turn produced
            // a table that supports row-actions.
            query: m.query_metadata ?? undefined,
            // Phase 40 (5/19, a reviewer Bug B) — restore charts so history
            // reload shows the rendered chart, not the marker text.
            charts: m.charts ?? undefined,
          };
        })
      );
    },
    []
  );

  /** Reset chat to blank state with a new session. */
  const resetChat = useCallback((newSessionId: string) => {
    setSessionId(newSessionId);
    // Phase 7B: persist via localStorage + TTL (was sessionStorage)
    persistSessionId(newSessionId);
    setMessages([]);
    // Phase 2 (5/27) — new session: re-enable context parcel send
    contextParcelSentRef.current = false;
  }, []);

  /** Phase B (7/10) — inject a re-opened saved chart/table as a fresh assistant
   * message. The server re-ran the DSL live and handed back the rendered
   * payload; we just append it to the current view (Export/Expand work on it
   * via the fresh query_id in `metadata`). */
  const appendSavedArtifact = useCallback((payload: {
    response: string;
    charts?: ChartConfig[];
    metadata?: QueryMetadata;
  }) => {
    const msg: Message = {
      id: generateId(),
      role: "assistant",
      content: payload.response || "",
      status: "done",
      charts: payload.charts,
      query: payload.metadata,
    };
    setMessages((prev) => [...prev, msg]);
  }, []);

  // W3 (7/9): `extra` carries the structured side-channel payloads — a refine
  // directive (chip click / Undo) and, later, a pin target. The TEXT stays the
  // human-readable transcript line; the machine payload rides body.refine.
  const sendMessage = useCallback(async (
    text: string,
    chipIntent?: string,
    extra?: import("../api/chat").SendExtra,
  ) => {
    if (!text.trim() || isLoading) return;

    const userMsg: Message = { id: generateId(), role: "user", content: text.trim() };
    const assistantMsg: Message = {
      id: generateId(), role: "assistant", content: "", status: "thinking",
      // 8/3 — capture the send verbatim so a retry replays it exactly.
      // Reconstructing it from the preceding user bubble loses chipIntent and
      // extra, which is how a drill-down or "County snapshot:" chip would
      // fall back into full classification on the retry.
      sourceSend: { text: text.trim(), chipIntent, extra },
    };

    setMessages((prev) => [...prev, userMsg, assistantMsg]);
    setIsLoading(true);

    let fullContent = "";
    let charts: ChartConfig[] = [];

    // Phase 2 (5/27) — send context parcel on first message of session only.
    let contextParcelToSend: ContextParcel | undefined;
    if (!contextParcelSentRef.current) {
      const cfg = getChatbotConfig();
      if (cfg.contextParcel) {
        contextParcelToSend = cfg.contextParcel;
        contextParcelSentRef.current = true;
      }
    }

    try {
      for await (const event of streamChat(text.trim(), sessionId, contextParcelToSend, chipIntent, extra)) {
        handleEvent(event, fullContent, charts, (updated, newContent, newCharts) => {
          fullContent = newContent;
          charts = newCharts;
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantMsg.id ? { ...m, ...updated } : m))
          );
        });
      }
    } catch (err) {
      console.error("[Market Intelligence] Chat error:", err);
      let errorMessage: string;
      if (err instanceof TypeError && (err.message.includes("fetch") || err.message.includes("network"))) {
        errorMessage = "Unable to connect to the server. Please check your connection and try again.";
      } else if (err instanceof DOMException && err.name === "AbortError") {
        errorMessage = "The request was cancelled. Please try again.";
      } else {
        errorMessage = "Something unexpected happened. Please try again.";
      }
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsg.id
            ? { ...m, content: errorMessage, status: "error" }
            : m
        )
      );
    } finally {
      setIsLoading(false);
    }
  }, [isLoading, sessionId]);

  // Phase 14b.3 / 14b.6c (5/6) — expand handler. Hits POST
  // /chat/expand/{query_id}, then INJECTS the returned rows into
  // the existing markdown table source so the same table grows in
  // place. Pre-14b.6 this appended a complete table block (header +
  // rows) which the markdown parser rendered as a SECOND table
  // beneath the first — the maintainer's 5/6 live test rejected that UX.
  //
  // Algorithm (in-place growth):
  //   1. Find the LAST consecutive block of `| ... |` lines in
  //      message.content (that's the existing table).
  //   2. Insert the new rows AFTER the last line of that block.
  //   3. React re-renders → markdownToHtml parses one table; user
  //      sees in-place growth, no second table.
  //
  // Errors are surfaced inline by appending a small italic note —
  // gracefully degrades when the cache TTL has expired.
  const expandMessage = useCallback(async (messageId: string) => {
    const target = messages.find((m) => m.id === messageId);
    if (!target || !target.query || !target.query.expandable) return;
    const { query_id, shown } = target.query;

    // Phase 26.J (5/13) — on the FIRST expand of this message, snapshot
    // the pre-expansion content + shown so the Collapse button can
    // restore them. Idempotent: subsequent expansions don't overwrite
    // the snapshot.
    const isFirstExpand = target.query.pre_expand_content === undefined;

    const result = await expandRows(query_id, shown, 10);
    if ("appended_rows_markdown" in result) {
      const newContent = _injectRowsInPlace(
        target.content,
        result.appended_rows_markdown
      );
      setMessages((prev) =>
        prev.map((m) =>
          m.id === messageId
            ? {
                ...m,
                content: newContent,
                // Phase 14.8.3 (5/7) — preserve `expandable` as the
                // "this table has row-actions" flag. Pre-fix bug: the stakeholder
                // 5/7 — clicking Expand to the cap downgraded
                // `expandable` to false, hiding the Export button as
                // collateral damage. The Expand button itself hides
                // via the dynamic "shown < total" check in
                // MessageBubble.tsx; we only update shown + total
                // here. `expandable` stays true so the Export button
                // remains available throughout.
                query: m.query
                  ? {
                      ...m.query,
                      shown: result.new_shown,
                      total: result.total,
                      // expandable: intentionally NOT updated
                      // Phase 26.J — snapshot on first expand only
                      pre_expand_content:
                        m.query.pre_expand_content ?? target.content,
                      pre_expand_shown:
                        m.query.pre_expand_shown ?? shown,
                    }
                  : m.query,
              }
            : m
        )
      );
      // Silence unused-variable lint for the captured isFirstExpand
      // value (we use it implicitly via the `??` snapshot guards).
      void isFirstExpand;
    } else {
      const errorNote = `\n\n*${result.message}*`;
      setMessages((prev) =>
        prev.map((m) =>
          m.id === messageId
            ? {
                ...m,
                content: m.content + errorNote,
                // On error (e.g., cache expired / 404), it's reasonable
                // to disable both buttons because the underlying state
                // is broken — the user should re-ask. This branch
                // remains as before.
                query: m.query
                  ? { ...m.query, expandable: false }
                  : m.query,
              }
            : m
        )
      );
    }
  }, [messages]);

  // Phase 26.J (5/13) — collapse handler. Restores the pre-expansion
  // snapshot captured on the first expand. a reviewer 5/13 Issue #6: "Could
  // users be able to collapse the list back again after expanding it?"
  // — yes, this is the symmetric affordance.
  const collapseMessage = useCallback((messageId: string) => {
    setMessages((prev) =>
      prev.map((m) => {
        if (m.id !== messageId) return m;
        if (!m.query || m.query.pre_expand_content === undefined) return m;
        return {
          ...m,
          content: m.query.pre_expand_content,
          query: {
            ...m.query,
            shown: m.query.pre_expand_shown ?? m.query.shown,
            // Clear the snapshot so a subsequent expand re-captures
            // the (now-collapsed) state. Side effect: clicking
            // Collapse fully unwinds; the user can expand again
            // afterwards without confusion.
            pre_expand_content: undefined,
            pre_expand_shown: undefined,
          },
        };
      })
    );
  }, []);

  return {
    messages,
    isLoading,
    sendMessage,
    loadConversation,
    resetChat,
    sessionId,
    expandMessage,
    collapseMessage,
    appendSavedArtifact,
  };
}

// Exported for unit tests (R1) — pure event→state-partial mapper, no React.
export function handleEvent(
  event: SSEEvent,
  currentContent: string,
  currentCharts: ChartConfig[],
  update: (partial: Partial<Message>, newContent: string, newCharts: ChartConfig[]) => void
) {
  switch (event.type) {
    case "thinking":
      update({ status: "thinking", content: "" }, currentContent, currentCharts);
      break;
    case "querying":
      update({ status: "querying", content: "" }, currentContent, currentCharts);
      break;
    case "token": {
      const newContent = currentContent + event.content;
      // R1: any real progress clears the watchdog note (explicit undefined —
      // update() spreads partials onto the message, so the key is overwritten).
      update(
        { status: "streaming", content: newContent, progressNote: undefined },
        newContent,
        currentCharts
      );
      break;
    }
    case "message":
      update(
        { status: "done", content: event.content, progressNote: undefined },
        event.content,
        currentCharts
      );
      break;
    case "clarify":
      update(
        { status: "clarify", content: event.content, progressNote: undefined },
        event.content,
        currentCharts
      );
      break;
    case "error":
      update(
        {
          status: "error",
          content: event.content,
          progressNote: undefined,
          // R3: streamChat tags terminal 401s locally; flag drives the CTA.
          ...(event.code === "auth_expired" ? { authExpired: true } : {}),
          // 8/3 — an error the user cannot clear by pressing a button. The
          // rate limit, a rejected input and the 24h budget cap all fail
          // identically on an immediate retry, so offering "Try again" is a
          // lie. Default stays retryable: the transient 5xx case is the whole
          // reason the button exists.
          ...(NON_RETRYABLE_CODES.has(event.code ?? "")
            ? { notRetryable: true }
            : {}),
        },
        event.content,
        currentCharts
      );
      break;
    case "chart": {
      try {
        const chartConfig = JSON.parse(event.content) as ChartConfig;
        const newCharts = [...currentCharts, chartConfig];
        update({ charts: newCharts }, currentContent, newCharts);
      } catch {
        // Skip malformed chart data
      }
      break;
    }
    case "metadata": {
      // Phase 14b.1 (5/5) — server's table-shape + eligibility payload.
      // Opens every chat stream BEFORE token streaming starts. We attach
      // it to the assistant Message so MessageBubble (Phase 14b.3+) can
      // render Expand / Download CSV buttons gated on
      // `query.expandable`. Malformed payloads are skipped silently —
      // missing metadata means no buttons, which is the safe default.
      try {
        const meta = JSON.parse(event.content) as QueryMetadata;
        if (meta && typeof meta === "object" && typeof meta.query_id === "string") {
          update({ query: meta }, currentContent, currentCharts);
        }
      } catch {
        // Malformed metadata — no buttons rendered, chat continues.
      }
      break;
    }
    case "followups": {
      // the stakeholder #4 — suggested next prompts (JSON string[]). Attach to the message so
      // MessageBubble can render them as chips that call onFollowup.
      try {
        const parsed = JSON.parse(event.content) as unknown;
        if (Array.isArray(parsed)) {
          const list = parsed.filter((s): s is string => typeof s === "string").slice(0, 4);
          if (list.length) update({ followups: list }, currentContent, currentCharts);
        }
      } catch {
        // Malformed follow-ups — render no chips, chat continues.
      }
      break;
    }
    case "refinements": {
      // W3 (7/9) — [{label, refine}] tighten chips. Defensive parse: anything
      // malformed → no chips, chat continues.
      try {
        const parsed = JSON.parse(event.content) as unknown;
        if (Array.isArray(parsed)) {
          const list = parsed
            .filter(
              (c): c is RefineChip =>
                !!c && typeof c === "object" &&
                typeof (c as RefineChip).label === "string" &&
                !!(c as RefineChip).refine && typeof (c as RefineChip).refine === "object"
            )
            .slice(0, 3);
          if (list.length) update({ refinements: list }, currentContent, currentCharts);
        }
      } catch {
        // Malformed refinements — render no chips.
      }
      break;
    }
    case "done":
      update({ status: "done", progressNote: undefined }, currentContent, currentCharts);
      break;
    case "status":
      // R1 (7/9) — the watchdog's "still working…" note is now RENDERED (it
      // round-tripped end-to-end but was dropped here since Batch Q T11, so
      // a 30s+ turn looked hung). Pre-token it becomes the TypingIndicator
      // label; mid-stream MessageBubble shows it as an italic note under the
      // partial content. The next real event (token/message/error/done)
      // clears it. Multiple status events: last-write-wins.
      if (typeof event.content === "string" && event.content) {
        update({ progressNote: event.content }, currentContent, currentCharts);
      }
      break;
    default:
      // Version-skew tolerance (D17): a newer backend may emit event types
      // this deployed bundle doesn't know. Ignoring them — never throwing,
      // never wiping state — is what lets the backend ship new events
      // before every WP page has the new bundle.
      break;
  }
}

// Phase 14b.6c (5/6) — inject new table rows into the existing
// markdown source so the same table grows in place. Find the LAST
// consecutive block of `| ... |` lines, insert the new rows after
// the last line of that block.
//
// Pre-14b.6c the widget concatenated `\n\n` + a full table block
// (header + separator + rows), which the markdown parser rendered
// as a SECOND table beneath the first. the maintainer's 5/6 live test
// rejected that UX. Phase 14b.6b made the server return rows-only
// markdown (no header, no separator); this helper drops them into
// the right spot.
//
// Edge cases handled:
//   - Multiple tables in the message: extend the LAST one (matches
//     user intent — they clicked Expand below a specific table).
//   - No table in the message (defensive — shouldn't happen because
//     query.expandable only fires when a table exists): fall back to
//     bare append. Worst case the widget's markdown parser starts a
//     new table from the orphan rows; user still sees the data.
//   - Empty appended rows (the cap-clamped case): pass through
//     unchanged so React doesn't re-render with no content.
function _injectRowsInPlace(
  existingContent: string,
  appendedRowsMarkdown: string
): string {
  const trimmed = appendedRowsMarkdown.trim();
  if (!trimmed) return existingContent;

  const lines = existingContent.split("\n");
  let lastTableLineIdx = -1;
  for (let i = lines.length - 1; i >= 0; i--) {
    const t = lines[i].trim();
    if (t.startsWith("|") && t.endsWith("|")) {
      lastTableLineIdx = i;
      break;
    }
  }

  if (lastTableLineIdx < 0) {
    // No table found (defensive). Fall back to bare append so the
    // user still sees the rows somewhere.
    return existingContent + "\n\n" + trimmed;
  }

  const newLines = [
    ...lines.slice(0, lastTableLineIdx + 1),
    ...trimmed.split("\n"),
    ...lines.slice(lastTableLineIdx + 1),
  ];
  return newLines.join("\n");
}
