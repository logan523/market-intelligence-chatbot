# Post-mortem: Export button missing on some result views

## Scope

This note uses only records already in this repository. It does not add
customer names, ticket IDs, or production metrics beyond what the source
comments and tests state.

This repository is the public reference build of the assistant shipped for
Land Portal. The widget source refers to the reporter as "the stakeholder."

## What the repository records

Two Export regressions are described in widget source and covered by tests.

### Fully shown tables had no Export button (6/19)

`widget/src/MessageBubble.tsx` and `widget/src/MessageBubble.test.ts` record
that Export was gated on `expandable`, which means the table was truncated
(`total > shown`). A fully shown table therefore had no Export button, even
though `/chat/csv/{query_id}` returns the cached result regardless of size.

The comments call this "the bug the stakeholder hit." The fix decoupled Export
from truncation. `isDownloadableTable` now requires a `query_id`, a rendered
table or chart, and a real `table_kind`. It does not read `expandable`.

### Chart-only aggregates had no Export button (6/29)

The same files record a second miss. Trend, by-state, by-month, and
single-entity aggregates can answer with prose and a chart and no markdown
table. `hasRenderedTable` was then false, so Export stayed hidden even though
the aggregate was cached and `/chat/csv/{query_id}` returned a spreadsheet.

The source comment says a live probe on 6/29 reproduced this in 5 of 8 common
queries. The requested behavior, quoted in the source, was to press download
after the chart appeared. The fix lets a chart satisfy "there is something to
export," while `table_kind !== "none"` still hides Export on no-data and
denial responses.

`widget/src/MessageBubble.render.test.ts` notes that the missing button had
regressed 4 or more times, which is why render-level tests were added on top
of the pure-function tests.

## Fix now in the code

`isDownloadableTable` in `widget/src/MessageBubble.tsx` is the gate. The
Export control in the same file uses that gate.

## Regression tests

- `widget/src/MessageBubble.test.ts`: Export on fully shown tables, truncated
  tables, every real `table_kind`, chart-only aggregates, and the negative
  cases (no table, `table_kind` none, missing `query_id`).
- `widget/src/MessageBubble.render.test.ts`: the Export control appears in
  the rendered bubble for a chart-only aggregate, a multi-row table, and a
  small fully shown table, and does not appear for no-data or metadata-free
  messages.

## What this repository does not contain

- A standalone incident ticket or customer email
- The raw 6/29 probe log beyond the summary in the source comments
- A statement that names Land Portal inside the Export comments themselves

Those gaps are why this note stays close to the comments and tests.
