import { authInit, getBackendUrl, getChatbotConfig, ContextParcel } from "./_auth";

export interface SSEEvent {
  // Phase 14b.1 (5/5) — `metadata` is a structured event opening every
  // chat stream. It carries the server-generated query_id + table
  // eligibility flags so the widget can gate the Expand and CSV
  // buttons (Phase 14b.3+). Like `chart`, the structured payload is
  // JSON-encoded into `content` and parsed by the consumer
  // (see `widget/src/hooks/useChat.ts`).
  type:
    | "thinking"
    | "querying"
    | "token"
    | "clarify"
    | "error"
    | "done"
    | "message"
    | "chart"
    | "metadata"
    // Batch Q T11 (6/9, D6) — watchdog progress note ("still working…").
    // The union is open-ended at runtime: SSEEvent arrives as parsed JSON,
    // so a NEWER backend can send types this build doesn't know. handleEvent
    // ignores unknown types by design (see its default case) — that
    // tolerance is the version-skew contract for WP-embedded bundles.
    | "status"
    // the stakeholder #4 — deterministic follow-up prompt chips (content is a JSON string[]).
    | "followups"
    // W3 (7/9) — refine chips: [{label, refine}] one-tap tighten suggestions.
    | "refinements";
  content: string;
  // R3 (7/9) — LOCAL-ONLY machine-readable error tag (the server never sends
  // it; it's attached by streamChat itself). "auth_expired" lets MessageBubble
  // render a Reload-page CTA instead of a bare error string.
  code?: string;
}

export interface Preset {
  label: string;
  query: string;
}

// Phase 7B (Apr 21 2026): status codes that are worth retrying ONCE.
// 502/503/504 are transient infrastructure blips. 401/429/400/422 are NOT —
// retrying those amplifies the problem (hammers rate limits, auth won't
// magically succeed, etc.).
const RETRYABLE_STATUSES: ReadonlySet<number> = new Set([502, 503, 504]);

function _errorCopy(status: number): string {
  // the stakeholder flagged "Unable to connect to the server" as uninformative. These
  // messages tell the user WHAT happened + WHAT to do.
  if (status === 401) return "Your session expired. Please refresh the page and sign in again.";
  if (status === 429) return "You've hit the rate limit. Please wait about a minute and try again.";
  if (status === 502 || status === 503 || status === 504)
    return "Our server is having a moment. Please try again in a few seconds.";
  if (status >= 500) return "The service is temporarily unavailable. Please try again in a moment.";
  if (status >= 400) return `The server rejected that request (${status}). Please rephrase and try again.`;
  return `Something went wrong (${status}). Please try again.`;
}

// R2 (7/9) — per-TURN idempotency key. One id is minted per streamChat() call
// and reused across ALL its internal retries (network/5xx/401), so the server
// can dedup the quota charge when a retry re-POSTs an already-charged turn.
function _mintTurnId(): string {
  return `t-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

// W3 (7/9): structured side-channel payloads for a turn — refine directive
// (chip click / Undo) and drill-down target. Rides alongside the human-readable
// text. (The W4 pin target was removed 7/10 with the pins feature.)
export interface SendExtra {
  refine?: Record<string, unknown>;
  drillDown?: { fips?: string; county?: string; state?: string; source_query_id?: string };
}

async function _postChatStream(
  message: string,
  sessionId: string,
  contextParcel?: ContextParcel | null,
  chipIntent?: string,
  turnId?: string,
  extra?: SendExtra
): Promise<Response> {
  const body: Record<string, unknown> = { message, session_id: sessionId };
  if (contextParcel) body.context_parcel = contextParcel;
  if (chipIntent) body.chip_intent = chipIntent; // WS3-L2 (7/9) welcome-chip hint
  if (turnId) body.turn_id = turnId; // R2 (7/9) idempotent quota charging
  if (extra?.refine) body.refine = extra.refine; // W3 structured refine
  if (extra?.drillDown) body.drill_down = extra.drillDown; // W5 county-row click
  const init = authInit({ "Content-Type": "application/json", "X-Session-ID": sessionId });
  return fetch(`${getBackendUrl()}/chat/stream`, { method: "POST", ...init, body: JSON.stringify(body) });
}

export async function* streamChat(
  message: string,
  sessionId: string,
  contextParcel?: ContextParcel | null,
  chipIntent?: string,
  extra?: SendExtra
): AsyncGenerator<SSEEvent> {
  // Phase 7B: one-shot retry with 2s backoff on transient failures.
  // We retry in two cases:
  //   (a) fetch() rejected outright — network disconnect / DNS failure
  //   (b) fetch() returned one of RETRYABLE_STATUSES (502/503/504)
  // Never retry 401 (auth won't self-heal), 429 (would amplify rate-limit),
  // 400/422 (bad request — retrying won't change the outcome).
  // R2 (7/9): one turn_id across every retry of this logical turn.
  const turnId = _mintTurnId();
  // R3 (7/9): remember which token the attempt used — the 401 retry below
  // fires ONLY if the host page swapped in a different one.
  let tokenUsed = getChatbotConfig().jwt;
  let response: Response;
  try {
    response = await _postChatStream(message, sessionId, contextParcel, chipIntent, turnId, extra);
    if (!response.ok && RETRYABLE_STATUSES.has(response.status)) {
      await new Promise((r) => setTimeout(r, 2000));
      response = await _postChatStream(message, sessionId, contextParcel, chipIntent, turnId, extra);
    }
  } catch (networkErr) {
    // Outright network failure — wait 2s and try once more.
    try {
      await new Promise((r) => setTimeout(r, 2000));
      response = await _postChatStream(message, sessionId, contextParcel, chipIntent, turnId, extra);
    } catch (secondErr) {
      // Both attempts failed. Surface a clear network error.
      yield {
        type: "error",
        content: "Unable to reach the server. Please check your connection and try again.",
      };
      return;
    }
  }

  // R3 (7/9): 401 handling. Blind retry with the same dead token is the
  // anti-pattern the comment above warns about — so instead: tell the host
  // page (it may re-localize a fresh JWT synchronously or via
  // MC_CHATBOT_UPDATE_JWT), then retry EXACTLY ONCE iff the token actually
  // changed. A 401 fires before the server's quota increment, so the re-POST
  // can never double-charge.
  if (response.status === 401) {
    try {
      window.dispatchEvent(new CustomEvent("mc:auth-expired"));
    } catch {
      // CustomEvent unavailable — skip the notification, keep the CTA path.
    }
    const freshJwt = getChatbotConfig().jwt;
    if (freshJwt && freshJwt !== tokenUsed) {
      tokenUsed = freshJwt;
      try {
        response = await _postChatStream(message, sessionId, contextParcel, chipIntent, turnId, extra);
      } catch {
        yield {
          type: "error",
          content: "Unable to reach the server. Please check your connection and try again.",
        };
        return;
      }
    }
  }

  if (!response.ok) {
    yield {
      type: "error",
      content: _errorCopy(response.status),
      // Machine-readable tag → MessageBubble renders the Reload CTA.
      ...(response.status === 401 ? { code: "auth_expired" } : {}),
      // 8/3 — a status this module already classifies as non-retryable must
      // not be handed a "Try again" button either. RETRYABLE_STATUSES is the
      // single source of truth for that judgement (see its comment above);
      // this just carries the same verdict to the UI layer.
      ...(!RETRYABLE_STATUSES.has(response.status) && response.status !== 401
        ? { code: "not_retryable" }
        : {}),
    };
    return;
  }

  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    const lines = buffer.split("\n\n");
    buffer = lines.pop() || "";

    for (const line of lines) {
      const trimmed = line.trim();
      if (trimmed.startsWith("data: ") || trimmed.startsWith("data:")) {
        const dataStr = trimmed.startsWith("data: ") ? trimmed.slice(6) : trimmed.slice(5);
        try {
          const data: SSEEvent = JSON.parse(dataStr);
          yield data;
        } catch {
          // Skip malformed events
        }
      }
    }
  }
}

export async function fetchPresets(): Promise<Preset[]> {
  try {
    const res = await fetch(`${getBackendUrl()}/presets`, authInit());
    if (!res.ok) return [];
    const data = await res.json();
    return data.presets ?? [];
  } catch {
    return [];
  }
}
