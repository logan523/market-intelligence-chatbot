// Phase 14b.3 (5/5) — POST helper for /chat/expand/{query_id}.
//
// Called by MessageBubble.tsx when the user clicks "Expand 10 more".
// Returns the next slice as a markdown string the widget can append
// directly to the message content. Server slices the cached frozen
// ES result, so visible-table ≡ expanded-table guaranteed (no drift).
import { authInit, getBackendUrl } from "./_auth";

export interface ExpandResponse {
  query_id: string;
  new_shown: number;
  total: number | null;
  expandable: boolean;
  // F4 third surface (6/11) — tightened from bare `string` to the wire
  // union (incl. "zip_aggregate") so widget branches on table_kind are
  // compiler-checked against what the backend actually sends.
  table_kind:
    | "property"
    | "aggregate"
    | "zip_aggregate"
    | "cross_index"
    | "comp"
    | "none";
  // Phase 14b.6b (5/6) — rows-only markdown (no header, no separator).
  // Caller injects these rows into the existing table source via
  // `useChat.expandMessage` so the SAME table grows in place.
  appended_rows_markdown: string;
}

export interface ExpandError {
  status: number;
  message: string;
}

// Phase 14b.3 — clamp to plan-defined max step size [1, 50]. Widget
// passes 10 by default per the +10/click cadence; server validates
// the same range.
export async function expandRows(
  queryId: string,
  shown: number,
  nMore: number = 10
): Promise<ExpandResponse | ExpandError> {
  const init = authInit({ "Content-Type": "application/json" });
  try {
    const res = await fetch(`${getBackendUrl()}/chat/expand/${encodeURIComponent(queryId)}`, {
      method: "POST",
      ...init,
      body: JSON.stringify({ shown, n_more: nMore }),
    });
    if (!res.ok) {
      // Try to surface the server's `detail` message for 404 ("session
      // expired") and 401 ("please sign in again"); fall back to a
      // generic copy if the body isn't JSON.
      let detail = "";
      try {
        const body = await res.json();
        detail = body?.detail || "";
      } catch {
        // body wasn't JSON
      }
      return {
        status: res.status,
        message: detail || _defaultErrorCopy(res.status),
      };
    }
    return (await res.json()) as ExpandResponse;
  } catch (e) {
    return {
      status: 0,
      message: "Couldn't reach the server. Check your connection and try again.",
    };
  }
}

function _defaultErrorCopy(status: number): string {
  if (status === 401) {
    return "Your session expired. Please refresh the page and sign in again.";
  }
  if (status === 404) {
    return "This conversation turn is no longer available for expansion. Please re-ask the question.";
  }
  if (status === 422) {
    // Validation failure — usually a widget-side bug. Keep the copy
    // honest but don't dump pydantic detail in the user's face.
    return "That expand request looks malformed. Please refresh and try again.";
  }
  if (status >= 500) {
    return "The server hit an issue while expanding rows. Please try again in a moment.";
  }
  return `Couldn't expand the table (${status}). Please try again.`;
}
