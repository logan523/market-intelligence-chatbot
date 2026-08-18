// Phase 14b.5 (5/5) — CSV download trigger.
//
// Hits GET /chat/csv/{query_id}, receives a CSV blob with the
// Content-Disposition filename, and triggers a browser download via
// URL.createObjectURL. Auth via existing JWT (anonymous → 401 surfaced
// to the caller as a friendly message).
import { authInit, getBackendUrl } from "./_auth";

export interface CsvDownloadError {
  status: number;
  message: string;
}

export interface CsvDownloadOk {
  status: 200;
  filename: string;
}

/**
 * Download CSV for the given query_id. Triggers a browser file save
 * via Blob + URL.createObjectURL. Returns either {status:200, filename}
 * on success or a {status, message} error envelope.
 *
 * The server caps at 100 rows + watermarks every row (anti-scrape,
 * the stakeholder 5/5). We don't surface those server-side caps in the widget;
 * the user just sees the file download.
 */
export async function downloadCsv(
  queryId: string
): Promise<CsvDownloadOk | CsvDownloadError> {
  const init = authInit();
  let response: Response;
  try {
    response = await fetch(
      `${getBackendUrl()}/chat/csv/${encodeURIComponent(queryId)}`,
      { method: "GET", ...init }
    );
  } catch {
    return {
      status: 0,
      message: "Couldn't reach the server. Check your connection and try again.",
    };
  }

  if (!response.ok) {
    let detail = "";
    try {
      const body = await response.json();
      detail = body?.detail || "";
    } catch {
      // body wasn't JSON
    }
    return {
      status: response.status,
      message: detail || _defaultErrorCopy(response.status),
    };
  }

  // Pull filename out of Content-Disposition. Format from server:
  //   `attachment; filename="market-property-abc12345.csv"`
  const filename = _parseFilename(
    response.headers.get("content-disposition") || ""
  );

  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    // Some browsers ignore `download` when the link isn't in the DOM;
    // append + click + remove is the most compatible pattern.
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  } finally {
    // Browsers retain the blob URL until revoked; release it after the
    // click trigger to avoid memory leaks on repeated downloads.
    URL.revokeObjectURL(url);
  }

  return { status: 200, filename };
}

function _parseFilename(contentDisposition: string): string {
  // Match `filename="..."` (quoted) or `filename=...` (bare). The
  // server always quotes, but parse both for robustness.
  const match = /filename="([^"]+)"/.exec(contentDisposition)
    || /filename=([^;]+)/.exec(contentDisposition);
  if (match && match[1]) {
    return match[1].trim();
  }
  return "market-export.csv";
}

function _defaultErrorCopy(status: number): string {
  if (status === 401) {
    return "Your session expired. Please refresh the page and sign in again.";
  }
  if (status === 404) {
    return "This conversation turn is no longer available for CSV export. Please re-ask the question.";
  }
  if (status >= 500) {
    return "The server hit an issue while building the CSV. Please try again in a moment.";
  }
  return `Couldn't download the CSV (${status}). Please try again.`;
}
