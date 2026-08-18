import React, { useState } from "react";
import { Message } from "./hooks/useChat";
import { TypingIndicator } from "./TypingIndicator";
import { ChartRenderer } from "./ChartRenderer";
import { submitMessageFeedback } from "./api/history";
import { downloadCsv } from "./api/csv";
import { extractRowEntity, formatFilterChips } from "./workingSet";

interface Props {
  message: Message;
  onFollowup?: (text: string) => void;
  // 8/3 — re-send the question that produced a failed answer. Optional so
  // every existing call site keeps compiling; when it is absent the button
  // simply does not render, which is exactly today's behaviour.
  onRetry?: () => void;
  // Suppresses a double-submit while another turn is already in flight.
  retryDisabled?: boolean;
  // W3 (7/9) — refine-chip click: label = the visible user turn, payload = the
  // deterministic merge the backend applies (no LLM interpretation).
  onRefine?: (label: string, refine: Record<string, unknown>) => void;
  // Phase B (7/10) — save this answer's chart/table. Provided only when the
  // backend saved-items surface exists (capability probe); resolves with
  // ok/error for button feedback. `suggestedLabel` seeds the saved item's name.
  onSave?: (queryId: string, suggestedLabel: string) => Promise<{ ok: boolean; error?: string }>;
  // W5 (7/9) — county-row click → deterministic drill-down. Rows are clickable
  // ONLY when the turn's metadata carries the drill capability (D3: the
  // slow/charging text path never ships as a click target).
  onDrillRow?: (entity: string, sourceQueryId: string | undefined) => void;
  onNegativeFeedback?: () => void;
  // Phase 14b.3 (5/5) — clicking "Expand 10 more" calls this with
  // the message id. useChat's handler reads message.query, hits
  // /chat/expand, and appends the returned markdown.
  onExpand?: (messageId: string) => void;
  // Phase 26.J (5/13) — a reviewer Issue #6. Clicking "Collapse" restores
  // the pre-expand snapshot (the original 20-row table). Optional so
  // historic call-sites continue to compile.
  onCollapse?: (messageId: string) => void;
}

// Phase 14b.3 — visible-row cap before transitioning to CSV-only
// (matches backend `routers/csv.py:_MAX_VISIBLE_ROWS`).
const MAX_VISIBLE_ROWS = 50;

/**
 * Converts markdown text to simple HTML for rendering.
 * Handles: ## headers, **bold**, tables, bullet lists, paragraphs.
 */
// the stakeholder 6/19 — the Export/download button must appear on EVERY table, not only
// truncated ones. The CSV endpoint (/chat/csv/{query_id}) returns the full
// cached result regardless of size, so Export depends only on "a real table
// was persisted" (a query_id + a rendered table + a real table_kind), NOT on
// `expandable` (which means "truncated" and gates the Expand button only).
// Pure + exported so the gate is unit-tested.
export function isDownloadableTable(
  // 8/6 — the extra optional fields are declared because the REAL argument is
  // server query metadata, which carries `expandable`, `shown` and `total`
  // alongside these two. Only query_id and table_kind are read (deliberately —
  // see the note above about not keying off `shown`), but declaring the narrow
  // shape made TypeScript's excess-property check reject the test that pins the
  // real server payload, and `npm run build` is `tsc && vite build`, so tsc
  // exiting 2 meant vite NEVER RAN.
  //
  // Consequence, measured 8/6: the committed bundle was last built 2026-07-28
  // while widget/src had moved on to 2026-08-05 — three commits, including an
  // accessibility pass and a clarify fix, that never reached a user. The portal
  // loads dist/market-intelligence-chatbot.iife.js directly. This is the 7/27
  // stale-artifact incident recurring, and the gate written on 7/27 to catch it
  // had never run because it triggered on pull_request only.
  //
  // Widening the declared input is safe: the body reads two fields and cannot
  // observe the others.
  query:
    | {
        query_id?: string;
        table_kind?: string | null;
        expandable?: boolean;
        shown?: number | null;
        total?: number | null;
      }
    | undefined,
  hasRenderedTable: boolean,
  // the stakeholder 6/29 ("once the chart has appeared, [I want to] press download CSV"):
  // a chart proves the aggregate data exists in cache even when the prose
  // rendered NO markdown table. Trend / by-state / by-month / single-entity
  // aggregates answer with prose + a chart and zero pipe-lines, so
  // hasRenderedTable is false and Export was hidden even though
  // /chat/csv/{query_id} returns a full export. Live probe 6/29: 5 of 8 common
  // aggregate queries had charts==1, table_kind=="aggregate", pipe_lines==0 and
  // a populated xlsx. Let a chart satisfy "is there something to export".
  // table_kind !== "none" still gates out true no-data / denial responses.
  hasChart: boolean = false,
): boolean {
  return (
    !!query?.query_id &&
    (hasRenderedTable || hasChart) &&
    !!query.table_kind &&
    query.table_kind !== "none"
  );
}

// Phase B (7/10) — save gate: a completed answer that rendered a chart or a
// table (any kind with real data) and has a query_id to re-run. Broader than
// the old pin gate on purpose — the maintainer wants to save charts AND tables, not just
// county shortlists. Mirrors isDownloadableTable's "there's something here to
// re-open" logic. Pure + exported so the gate is unit-tested.
export function isSavableResult(
  message: { status?: string; query?: { query_id?: string; table_kind?: string | null } },
  hasRenderedTable: boolean,
  hasChart: boolean = false,
): boolean {
  return (
    message.status === "done" &&
    isDownloadableTable(message.query, hasRenderedTable, hasChart)
  );
}

export function markdownToHtml(md: string): string {
  // Normalize all line endings to \n
  const lines = md.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
  const html: string[] = [];
  let inTable = false;
  let inList = false;
  let inBlockquote = false;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();

    // Skip empty lines (end list/table/blockquote context)
    if (!trimmed) {
      if (inTable) { html.push("</tbody></table>"); inTable = false; }
      if (inList) { html.push("</ul>"); inList = false; }
      if (inBlockquote) { html.push("</blockquote>"); inBlockquote = false; }
      continue;
    }

    // Horizontal rule: a line of only dashes/underscores/asterisks (>=3) with
    // NO pipe — a bare "---" divider. Render <hr> instead of leaking literal
    // dashes into a <p> (the property-report path used to emit these). QF4.
    if (!trimmed.includes("|") && /^[-_*]{3,}$/.test(trimmed)) {
      if (inTable) { html.push("</tbody></table>"); inTable = false; }
      if (inList) { html.push("</ul>"); inList = false; }
      if (inBlockquote) { html.push("</blockquote>"); inBlockquote = false; }
      html.push('<hr class="mc-hr" />');
      continue;
    }

    // Markdown headers
    if (trimmed.startsWith("## ")) {
      if (inTable) { html.push("</tbody></table>"); inTable = false; }
      if (inList) { html.push("</ul>"); inList = false; }
      if (inBlockquote) { html.push("</blockquote>"); inBlockquote = false; }
      html.push(`<h3 class="mc-section-header">${escapeAndBold(trimmed.slice(3))}</h3>`);
      continue;
    }
    if (trimmed.startsWith("# ")) {
      if (inTable) { html.push("</tbody></table>"); inTable = false; }
      if (inList) { html.push("</ul>"); inList = false; }
      if (inBlockquote) { html.push("</blockquote>"); inBlockquote = false; }
      html.push(`<h3 class="mc-section-header">${escapeAndBold(trimmed.slice(2))}</h3>`);
      continue;
    }

    // Blockquote lines (> text)
    if (trimmed.startsWith("> ")) {
      if (inTable) { html.push("</tbody></table>"); inTable = false; }
      if (inList) { html.push("</ul>"); inList = false; }
      if (!inBlockquote) { html.push('<blockquote class="mc-blockquote">'); inBlockquote = true; }
      html.push(`<p>${escapeAndBold(trimmed.slice(2))}</p>`);
      continue;
    }

    // Table separator row — piped (|---|---|) or pipe-less (---|---|---). Skip
    // it either way. (Phase B.1 QF4 — Sonnet sometimes omits the outer pipes,
    // which previously fell through to a literal <p> of dashes.)
    if (
      /^\|[\s\-:|]+\|$/.test(trimmed) ||
      (trimmed.includes("|") && trimmed.includes("-") && /^[\s\-:|]+$/.test(trimmed))
    ) {
      continue; // Skip separator rows
    }

    // Table rows — must start and end with |
    if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
      if (inList) { html.push("</ul>"); inList = false; }
      if (inBlockquote) { html.push("</blockquote>"); inBlockquote = false; }
      const cells = trimmed.slice(1, -1).split("|").map(c => c.trim());
      if (!inTable) {
        html.push('<table class="mc-table"><thead><tr>');
        cells.forEach(c => html.push(`<th>${escapeAndBold(c)}</th>`));
        html.push("</tr></thead><tbody>");
        inTable = true;
      } else {
        html.push("<tr>");
        cells.forEach(c => html.push(`<td>${escapeAndBold(c)}</td>`));
        html.push("</tr>");
      }
      continue;
    }

    // Bullet list items
    if (trimmed.startsWith("- ") || trimmed.startsWith("• ")) {
      if (inTable) { html.push("</tbody></table>"); inTable = false; }
      if (inBlockquote) { html.push("</blockquote>"); inBlockquote = false; }
      if (!inList) { html.push('<ul class="mc-list">'); inList = true; }
      html.push(`<li>${escapeAndBold(trimmed.slice(2))}</li>`);
      continue;
    }

    // Plain text paragraph
    if (inTable) { html.push("</tbody></table>"); inTable = false; }
    if (inList) { html.push("</ul>"); inList = false; }
    if (inBlockquote) { html.push("</blockquote>"); inBlockquote = false; }
    html.push(`<p>${escapeAndBold(trimmed)}</p>`);
  }

  if (inTable) html.push("</tbody></table>");
  if (inList) html.push("</ul>");
  if (inBlockquote) html.push("</blockquote>");

  return html.join("");
}

/** Escape HTML entities, convert **bold** / *italic* / _italic_ markers, and linkify URLs */
function escapeAndBold(text: string): string {
  return linkify(
    text
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      // Browser QA (7/3, comp engine) — single-asterisk and underscore italics
      // rendered as LITERAL markers ("*These comps reflect…*", "_Why these
      // comps…_"). Bounded to one line, non-greedy, and run AFTER **bold** so
      // the bold rule can't be broken. Underscores only when wrapping the
      // whole segment at word boundaries (avoids snake_case identifiers).
      .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>")
      .replace(/(^|\s)_([^_\n]+)_(?=\s|[.,;:!?)]|$)/g, "$1<em>$2</em>")
      .replace(/⚠️/g, "⚠️"), // Preserve emoji
  );
}

/** Phase 7T (4/29) - a reviewer UX feedback: bare https:// URLs in the
 * "View on Portal:" line rendered as plain text because the custom
 * markdown renderer had no linkification path. Now we wrap any bare
 * https?:// URL in <a target="_blank" rel="noopener">.
 *
 * Also handles markdown-style [text](url) - converted first so the
 * bare-URL pass doesn't double-wrap.
 */
const _MD_LINK_PATTERN = /\[([^\]]+)\]\((https?:\/\/[^\s<>"\)]+)\)/g;
const _BARE_URL_PATTERN = /(https?:\/\/[^\s<>"]+)/g;

function linkify(html: string): string {
  // First pass: markdown-style [text](url) -> <a> tags
  html = html.replace(_MD_LINK_PATTERN, (_match, text, url) => {
    return `<a href="${url}" target="_blank" rel="noopener">${text}</a>`;
  });
  // Second pass: bare URLs. Skip those already inside <a href="..."> tags
  // by splitting on anchor pairs and only linkifying the segments outside.
  const parts = html.split(/(<a [^>]*>.*?<\/a>)/g);
  for (let i = 0; i < parts.length; i++) {
    if (parts[i].startsWith("<a ")) continue; // already an anchor
    parts[i] = parts[i].replace(_BARE_URL_PATTERN, (url) => {
      const trailingMatch = url.match(/[.,!?;:)\]]+$/);
      const trailing = trailingMatch ? trailingMatch[0] : "";
      const cleanUrl = trailing ? url.slice(0, -trailing.length) : url;
      return `<a href="${cleanUrl}" target="_blank" rel="noopener">${cleanUrl}</a>${trailing}`;
    });
  }
  return parts.join("");
}

export const MessageBubble: React.FC<Props> = ({
  message, onFollowup, onRefine, onSave, onDrillRow, onNegativeFeedback, onExpand, onCollapse,
  onRetry, retryDisabled,
}) => {
  const isUser = message.role === "user";
  const showTyping =
    !isUser && (message.status === "thinking" || message.status === "querying");
  const [feedbackState, setFeedbackState] = useState<"none" | "up" | "down">("none");
  const [isExpanding, setIsExpanding] = useState(false);
  const [isDownloadingCsv, setIsDownloadingCsv] = useState(false);
  const [csvError, setCsvError] = useState<string | null>(null);
  // Phase B (7/10) — Save button lifecycle. "saved" is sticky for this render;
  // errors surface in the same slot pattern as csvError.
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved">("idle");
  const [saveError, setSaveError] = useState<string | null>(null);

  // Auto-label a saved chart/table: prefer the working-set chips
  // ("TN · DOM < 90 · 5–10 ac"), else the answer's first bold heading, else a
  // generic name. Cap 140 (the backend label limit).
  const suggestedSaveLabel = (): string => {
    const chips = formatFilterChips(
      (message.query as { active_filters?: import("./workingSet").ActiveFilters } | undefined)
        ?.active_filters,
    );
    const fromChips = chips.map((c) => c.label).join(" · ");
    if (fromChips) return fromChips.slice(0, 140);
    const heading = (message.content.match(/\*\*(.+?)\*\*/) || [])[1];
    if (heading) return heading.trim().slice(0, 140);
    const firstLine = message.content.split("\n").map((l) => l.trim()).find(Boolean);
    return (firstLine || "Saved view").replace(/[#*_>`]/g, "").trim().slice(0, 140);
  };

  const handleSaveClick = async () => {
    if (!onSave || !message.query?.query_id || saveState !== "idle") return;
    setSaveState("saving");
    setSaveError(null);
    const res = await onSave(message.query.query_id, suggestedSaveLabel());
    if (res.ok) {
      setSaveState("saved");
    } else {
      setSaveState("idle");
      setSaveError(res.error || "Couldn't save this view.");
    }
  };

  // Phase 14b.6d (5/6) — both buttons always visible side-by-side
  // when the table is expandable. Pre-14b.6 the CSV button was gated
  // on `shown >= 50` (only appeared after the user clicked Expand to
  // the cap); the maintainer's 5/6 feedback: "ideally you have the ability to
  // just click Export to CSV and that returns only the first 100
  // results available from the first table". CSV is independent of
  // expand — both are always available when the table has more than
  // the visible 20 rows.
  //
  // Visibility rules:
  //   - Action row (Expand + CSV) shows when the server flagged the
  //     table as expandable (i.e., total > 20).
  //   - Expand button hides once visible rows hit the 50 cap; CSV
  //     button stays.
  // Phase 14b.1 / 14.8.3 — `expandable` means "this table has row-actions"
  // (Expand and Export). Once set true at initial-stream metadata, it
  // stays true for the lifetime of the message — the Export button
  // should always be available for any table-bearing turn.
  // Phase 45d (5/21, a reviewer): backend metadata.expandable is computed BEFORE
  // Sonnet streams, so it can't predict "No Investment-Grade Data Available"
  // or other denial prose. Gate the action row on actual rendered content
  // containing a markdown data row (header + separator + at least one row).
  // Three pipe-bearing lines or more is the minimum for a valid table; one
  // line of header-only would render an empty visual table.
  const hasRenderedTable = (() => {
    const content = message.content || "";
    const pipeLines = content
      .split("\n")
      .filter((line) => line.startsWith("|") && line.endsWith("|"));
    return pipeLines.length >= 3;
  })();
  const hasExpandableTable =
    message.query?.expandable === true &&
    !!message.query?.query_id &&
    hasRenderedTable;
  // the stakeholder 6/19: Export on ALL tables (see isDownloadableTable above). This is a
  // superset of hasExpandableTable — every truncated table is also downloadable.
  // the stakeholder 6/29: also export when a chart rendered but no markdown table did — the
  // aggregate behind the chart is cached and exportable via /chat/csv.
  const hasChart = (message.charts?.length ?? 0) > 0;
  const hasDownloadableTable = isDownloadableTable(
    message.query,
    hasRenderedTable,
    hasChart,
  );
  const underVisibleCap =
    !!message.query && message.query.shown < MAX_VISIBLE_ROWS;
  // Phase 14.8.3 (5/7) — dynamic "more rows available" check, separate
  // from the static `expandable` table-has-actions flag. the stakeholder flagged
  // 5/7: clicking Expand to the cap was hiding the Export button.
  // Fix: gate Expand on this dynamic check; gate Export on the static
  // `hasExpandableTable` flag. CSV stays visible after full expansion.
  const moreRowsAvailable =
    !!message.query &&
    (message.query.total === null || message.query.shown < message.query.total);
  // Action row shows whenever there's a downloadable table (Export) — the
  // superset that also covers expandable tables (Expand/Collapse).
  const showActions = hasDownloadableTable;
  const showExpandButton =
    hasExpandableTable && underVisibleCap && moreRowsAvailable && !!onExpand;
  // Phase 26.J (5/13) — a reviewer Issue #6: collapse-after-expand. The
  // pre-expand snapshot is captured the first time the user clicks
  // Expand; presence of the snapshot = "this message has been
  // expanded at least once" = show Collapse.
  const isExpanded =
    !!message.query && message.query.pre_expand_content !== undefined;
  // Phase 45i (5/26, a reviewer Issue #6c) — non-conflicting fix for
  // "Export available when table is partially hidden/truncated".
  //
  // a reviewer's case (5/24):  user hasn't clicked Expand yet, table shows
  // 20 of 50 rows, Export visible. She wants Export HIDDEN here
  // because the user can't export rows they haven't seen — they need
  // to click Expand first.
  //
  // the stakeholder's case (Phase 14.8.3, 5/7): user clicked Expand to the cap
  // (e.g., shown=50, total=80), Expand button disappears, the stakeholder wants
  // Export to STAY VISIBLE so users can still pull the CSV.
  //
  // The two are NOT in conflict — they target different states.
  // Discriminate by `isExpanded`:
  //   - Pre-expand + more rows available → hide CSV (a reviewer)
  //   - Post-expand (any state)         → show CSV (the stakeholder)
  //   - No expansion needed (small)     → show CSV (no regression)
  //
  // `isExpanded` is set the first time the user clicks Expand
  // (pre_expand_content snapshot present). `!moreRowsAvailable`
  // means there's nothing left to expand (small table or fully
  // loaded), so Export should be available immediately.
  // Phase 45k.B.13 (a reviewer #3) — at the 50-row visible cap with MORE rows that
  // only the CSV exposes. The Expand button has hidden (underVisibleCap false),
  // so the table can't grow further in-place. Keep Export available here and
  // render an honest note (below) so "of N" never implies the extra rows are
  // one more click away — they're download-only.
  const atCapWithMore =
    !!message.query &&
    message.query.shown >= MAX_VISIBLE_ROWS &&
    message.query.total !== null &&
    message.query.total > message.query.shown;
  // the stakeholder 6/19: Export shows on EVERY table. Previously gated on
  // hasExpandableTable + a display-state condition (a reviewer 5/24 hid it
  // pre-expand on truncated tables); the stakeholder overrides — all tables are
  // downloadable and the CSV endpoint always returns the full cached set.
  const showCsvButton = hasDownloadableTable;
  const showCollapseButton =
    hasExpandableTable && isExpanded && !!onCollapse;

  const handleExpandClick = async () => {
    if (!onExpand || isExpanding) return;
    setIsExpanding(true);
    try {
      await onExpand(message.id);
    } finally {
      setIsExpanding(false);
    }
  };

  const handleCollapseClick = () => {
    if (!onCollapse) return;
    onCollapse(message.id);
  };

  const handleCsvClick = async () => {
    if (!message.query?.query_id || isDownloadingCsv) return;
    setIsDownloadingCsv(true);
    setCsvError(null);
    try {
      const result = await downloadCsv(message.query.query_id);
      // Discriminate by presence of `message` (only on the error
      // shape — CsvDownloadOk has no `message` field).
      if ("message" in result) {
        setCsvError(result.message);
      }
    } finally {
      setIsDownloadingCsv(false);
    }
  };

  if (isUser) {
    return (
      <div className="mc-msg mc-msg-user">
        <div className="mc-msg-content">{message.content}</div>
      </div>
    );
  }

  if (showTyping) {
    return (
      <div className="mc-msg mc-msg-assistant">
        {/* R1 (7/9): the watchdog note replaces the stage label pre-token */}
        <TypingIndicator
          status={message.status as "thinking" | "querying"}
          note={message.progressNote}
        />
      </div>
    );
  }

  const isComplete = message.status === "done" || message.status === "error" || message.status === "clarify";
  const isStreaming = !isComplete && message.status === "streaming";

  const html = markdownToHtml(message.content);

  // Phase 14.8.2 (5/7) — attach the action buttons to the table edge.
  // the stakeholder flagged on 5/7: "the expand and export buttons are at the
  // bottom of the chat, instead of at the bottom of the table, alot
  // of times the table has chat under it, but interacting with the
  // table should be up with the table not under all of the paragraphs
  // of chat."
  // Solution: split the rendered HTML at the LAST `</table>` tag and
  // insert the action button row between the two halves. Trailing
  // prose (e.g., "Filters applied:" footer + "View on Portal:" link)
  // appears AFTER the buttons. Defaults to original placement (end
  // of message) when there's no table or we're still streaming.
  const TABLE_END_MARKER = "</table>";
  const lastTableEnd = html.lastIndexOf(TABLE_END_MARKER);
  const splitTable =
    showActions && isComplete && lastTableEnd !== -1;
  const htmlBeforeTableEnd = splitTable
    ? html.slice(0, lastTableEnd + TABLE_END_MARKER.length)
    : html;
  const htmlAfterTableEnd = splitTable
    ? html.slice(lastTableEnd + TABLE_END_MARKER.length)
    : "";

  const handleFeedback = async (isPositive: boolean) => {
    const newState = isPositive ? "up" : "down";
    if (feedbackState === newState) return;
    setFeedbackState(newState);
    await submitMessageFeedback(message.id, isPositive);
    if (!isPositive && onNegativeFeedback) {
      onNegativeFeedback();
    }
  };

  // Phase 14.8.2 (5/7) — extracted into a variable so we can render it
  // in two possible positions depending on `splitTable`. Same JSX as
  // before; the split path renders this between table and trailing
  // prose, the non-split path renders this at the end as before.
  const buttonsBlock = showActions && isComplete && (
    <div className="mc-msg-actions">
      {atCapWithMore && message.query && (
        // Phase 45k.B.13 (a reviewer #3) — honest cap disclosure. The table shows
        // the first 50 rows; the rest are CSV-only. Self-contained inline
        // style (widget CSS lives in main.tsx, which is out of scope here).
        <span
          className="mc-msg-action-count"
          style={{ alignSelf: "center", marginRight: "8px", opacity: 0.8 }}
        >
          Showing {message.query.shown} of {message.query.total} — Export for
          all {message.query.total}
        </span>
      )}
      {showExpandButton && (
        <button
          className="mc-msg-action-btn"
          onClick={handleExpandClick}
          disabled={isExpanding}
          aria-label="Expand 10 more rows"
        >
          {isExpanding ? "Loading…" : "Expand 10 more"}
          {message.query && message.query.total !== null && (
            <span className="mc-msg-action-count">
              {" "}
              ({message.query.shown} of {message.query.total})
            </span>
          )}
        </button>
      )}
      {showCollapseButton && (
        <button
          className="mc-msg-action-btn mc-msg-action-btn--secondary"
          onClick={handleCollapseClick}
          aria-label="Collapse table back to original size"
        >
          Collapse
        </button>
      )}
      {showCsvButton && (
        <button
          className="mc-msg-action-btn mc-msg-action-btn--secondary"
          onClick={handleCsvClick}
          disabled={isDownloadingCsv}
          aria-label="Export to Excel"
        >
          {isDownloadingCsv ? "Preparing…" : "Export"}
        </button>
      )}
      {/* Phase 2 (the stakeholder 6/4) — "Show on map" as a BUTTON next to Export CSV
          (the stakeholder: "put the show on map button by export csv"). Opens the Market
          Comps deep-link from comp_metadata.map_url in a new tab. */}
      {message.query?.map_url && (
        <a
          className="mc-msg-action-btn mc-msg-action-btn--secondary"
          href={message.query.map_url}
          target="_blank"
          rel="noopener noreferrer"
          aria-label="Show on map"
          onClick={(e) => {
            // a reviewer spec (7/28) — prefer the in-page function when the portal
            // provides it. The widget is a plain IIFE on the portal's page (no
            // iframe), so window is shared; the Shadow DOM only isolates CSS.
            //
            // Why this is better than the href: the URL re-derives comps from
            // FILTERS, so the map computed its own set and showed a different
            // number than the answer ("22 comps reported, 108 on the map").
            // Passing ids means the map shows exactly these comps, and it has
            // no length ceiling.
            //
            // Guarded, not assumed: if the portal hasn't shipped the function
            // yet, or the widget is embedded somewhere else, we fall through to
            // the normal link. Load order can't break it either — this is read
            // at click time, not at mount.
            const openComps = (window as unknown as Record<string, unknown>)
              .MC_OPEN_COMPS;
            const ids = message.query?.comp_ids;
            if (typeof openComps === "function" && ids && ids.length > 0) {
              e.preventDefault();
              try {
                (openComps as (i: number[], s?: unknown) => void)(
                  ids,
                  message.query?.comp_subject ?? undefined,
                );
              } catch {
                // The portal threw — send them to the link rather than
                // swallowing the click and leaving the button dead.
                window.open(
                  message.query!.map_url!, "_blank", "noopener,noreferrer",
                );
              }
            }
          }}
        >
          Show on map
        </a>
      )}
      {/* Phase B (7/10) — Save this chart/table. onSave is only provided when
          the backend saved-items surface exists (useSaved capability probe), so
          this renders nothing when SAVED_ITEMS_ENABLED is off. Any answer with a
          chart or a table (a query_id to re-run) is savable. */}
      {onSave && isSavableResult(message, hasRenderedTable, hasChart) && (
        <button
          className="mc-msg-action-btn mc-msg-action-btn--secondary"
          onClick={handleSaveClick}
          disabled={saveState === "saving" || saveState === "saved"}
          aria-label="Save this chart or table"
        >
          {saveState === "saved" ? "Saved ✓" : saveState === "saving" ? "Saving…" : "☆ Save"}
        </button>
      )}
      {/* the stakeholder 7/20 #3 — tell the user what happened after Save (it was silent). */}
      {onSave && saveState === "saved" && (
        <div className="mc-msg-save-confirm">Saved — find it in History → Saved.</div>
      )}
      {saveError && <div className="mc-msg-csv-error">{saveError}</div>}
      {csvError && <div className="mc-msg-csv-error">{csvError}</div>}
    </div>
  );

  // W5 (7/9) — drillable county rows. React event delegation on the wrapper
  // (React 18 listens at the createRoot container INSIDE the shadow root, so
  // events from dangerouslySetInnerHTML content bubble to it normally — no
  // post-render DOM pass, survives Expand's innerHTML growth). Gated on: the
  // handler, a complete turn, a county-keyed table kind, AND the metadata
  // drill capability flag (backend DRILL_DOWN_ENABLED).
  const isDrillable =
    !!onDrillRow &&
    isComplete &&
    message.status === "done" &&
    (message.query?.table_kind === "aggregate" ||
      message.query?.table_kind === "cross_index") &&
    (message.query?.active_filters as { drill_down?: boolean } | undefined)
      ?.drill_down === true;

  const handleContentClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!isDrillable || !onDrillRow) return;
    const target = e.target as HTMLElement;
    // Portal links inside cells must keep working; a text selection means
    // the user is copying, not drilling.
    if (target.closest("a")) return;
    const sel = window.getSelection?.();
    if (sel && !sel.isCollapsed) return;
    const td = target.closest("td");
    const row = td?.parentElement;
    if (!td || !row || row.parentElement?.tagName !== "TBODY") return;
    const firstCell = row.querySelector("td");
    const entity = extractRowEntity(firstCell?.textContent);
    if (entity) onDrillRow(entity, message.query?.query_id);
  };

  return (
    <div className="mc-msg mc-msg-assistant">
      <div
        className={`mc-msg-content${isStreaming ? " mc-streaming-text" : ""}${isDrillable ? " mc-msg-content--drillable" : ""}`}
        onClick={handleContentClick}
        dangerouslySetInnerHTML={{ __html: htmlBeforeTableEnd + (isStreaming ? '<span class="mc-cursor"></span>' : "") }}
      />
      {/* R1 (7/9): mid-stream watchdog note — tokens exist so no TypingIndicator
          is on screen; without this, a stall AFTER first token is invisible
          (the exact bug class R1 fixes). Reuses the typing-label styling. */}
      {isStreaming && message.progressNote && (
        <span className="mc-typing-label mc-progress-note">{message.progressNote}</span>
      )}
      {/* R3 (7/9): terminal auth error → one-click recovery. A WP page reload
          re-localizes a fresh JWT — the only guaranteed refresh path until
          a reviewer wires MC_CHATBOT_UPDATE_JWT. */}
      {message.status === "error" && message.authExpired && (
        <div className="mc-msg-actions">
          <button
            className="mc-msg-action-btn"
            onClick={() => window.location.reload()}
          >
            Reload page
          </button>
        </div>
      )}
      {/* 8/3 — every NON-auth failure was a dead end. A network drop, a 5xx,
          a 429 or an aborted watchdog rendered as plain text with no control
          of any kind, so the only way forward was to retype the question.
          The copy was already good ("Our server is having a moment...") —
          what was missing was the action it invites. */}
      {message.status === "error" && !message.authExpired && onRetry && (
        <div className="mc-msg-actions">
          <button
            className="mc-msg-action-btn"
            onClick={onRetry}
            disabled={retryDisabled}
          >
            Try again
          </button>
        </div>
      )}
      {/* Phase 14.8.2 split — buttons immediately after the table */}
      {splitTable && buttonsBlock}
      {/* Phase 14.8.2 — trailing prose AFTER the buttons */}
      {splitTable && htmlAfterTableEnd && (
        <div
          className="mc-msg-content mc-msg-content--trailing"
          dangerouslySetInnerHTML={{ __html: htmlAfterTableEnd }}
        />
      )}
      {message.charts && message.charts.length > 0 && (
        <div className="mc-charts-wrapper">
          {message.charts.map((chart, idx) => (
            <ChartRenderer key={idx} config={chart} />
          ))}
        </div>
      )}
      {/* Phase 14.8.2 — non-split fallback: buttons at the end (original
          placement). Educational/conversational/error responses with no
          table land here so the UI degrades gracefully. */}
      {!splitTable && buttonsBlock}
      {/* the stakeholder #4 — follow-up prompt chips. Tapping one sends it (onFollowup ->
          sendMessage). Rendered under the answer, above the feedback thumbs.
          W3 (7/9): refine chips share the SAME rail (two stacked chip rows is
          noise) but render FIRST with a --refine modifier + filter glyph —
          "narrows this result" vs "asks a new question". A refine click sends
          the label as the visible turn + the machine payload via onRefine.
          3-button TOTAL budget — refine chips first, follow-ups fill what's
          left. (The Save action lives in the answer's action row, not here.) */}
      {isComplete && message.status !== "error" && (() => {
        const refineChips = onRefine ? (message.refinements ?? []) : [];
        const followupChips = onFollowup ? (message.followups ?? []) : [];
        // 3 buttons TOTAL. Refine renders first but yields a slot so both
        // KINDS present get on the rail (refine ⊳ / follow-up) instead of one
        // kind monopolizing it.
        const RAIL_BUDGET = 3;
        const rfMax = RAIL_BUDGET - (followupChips.length > 0 ? 1 : 0);
        const rf = refineChips.slice(0, Math.max(0, rfMax));
        const fu = followupChips.slice(0, Math.max(0, RAIL_BUDGET - rf.length));
        if (rf.length === 0 && fu.length === 0) return null;
        return (
          <div className="mc-followups">
            {rf.map((c, i) => (
              <button
                key={`r${i}`}
                type="button"
                className="mc-followup-chip mc-followup-chip--refine"
                onClick={() => onRefine!(c.label, c.refine)}
                aria-label={`Narrow these results: ${c.label}`}
              >
                {c.label}
              </button>
            ))}
            {fu.map((f, i) => (
              <button
                key={i}
                type="button"
                className="mc-followup-chip"
                onClick={() => onFollowup!(f)}
                aria-label={`Ask a follow-up: ${f}`}
              >
                {f}
              </button>
            ))}
          </div>
        );
      })()}
      {isComplete && message.status !== "error" && (
        <div className="mc-msg-feedback">
          <button
            className={`mc-msg-thumb ${feedbackState === "up" ? "mc-msg-thumb--active" : ""}`}
            onClick={() => handleFeedback(true)}
            aria-label="Thumbs up"
          >
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M14 9V5a3 3 0 00-3-3l-4 9v11h11.28a2 2 0 002-1.7l1.38-9a2 2 0 00-2-2.3H14z" />
              <path d="M7 22H4a2 2 0 01-2-2v-7a2 2 0 012-2h3" />
            </svg>
          </button>
          <button
            className={`mc-msg-thumb ${feedbackState === "down" ? "mc-msg-thumb--active" : ""}`}
            onClick={() => handleFeedback(false)}
            aria-label="Thumbs down"
          >
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M10 15v4a3 3 0 003 3l4-9V2H5.72a2 2 0 00-2 1.7l-1.38 9a2 2 0 002 2.3H10z" />
              <path d="M17 2h2.67A2.31 2.31 0 0122 4v7a2.31 2.31 0 01-2.33 2H17" />
            </svg>
          </button>
        </div>
      )}
    </div>
  );
};
