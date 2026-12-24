# Market Intelligence Chatbot

A production-shaped AI analytics assistant that answers plain-English questions about land and real estate by generating Elasticsearch queries, then checks both the query and the answer with deterministic guardrails before anything reaches the user.

This is the public reference build of the assistant shipped for **Land Portal**, a land data provider, where it runs over an index of 27M+ property records (about 27 million total records, per [`docs/DEMO_QUERIES.md`](docs/DEMO_QUERIES.md); the architecture notes cite 28.5M). The repo contains code and public reference geography only. It ships no client data, and it expects your own Elasticsearch cluster, your own LLM API key, and an index matching [`docs/DATA_DICTIONARY.md`](docs/DATA_DICTIONARY.md).

**Stack:** Python / FastAPI backend with SSE streaming, Claude for intent, query generation and narration, Elasticsearch, Redis caching, and an embeddable React / TypeScript chat widget (single IIFE bundle, Shadow DOM).

## The problem it solves

Business users want answers from a large property database without writing queries. Letting an LLM write database queries and narrate results creates two failure modes that matter in production:

1. **The query can be wrong or unsafe.** The model can reference fields that do not exist, or emit operations that modify data.
2. **The answer can be wrong even when the query was right.** The model can state a price, percentage, county or table that the returned data does not support.

The design treats the LLM as an untrusted component on both sides of the database: every generated query is validated before execution, and every generated answer is checked against the data it was built from.

## Governed data-to-agent architecture

```
User message
  -> input validation (length, zero-width chars, spam, prompt-injection patterns, rate limits)
  -> intent classification (answerable / ambiguous / out of scope)
  -> query generation (LLM, tool-use constrained output, self-correction up to 3 attempts)
  -> query guardrails (field allowlist, write-key blocking, result-size cap, ES _validate/query)
  -> Elasticsearch execution (read-only key)
  -> deterministic rendering (tables, charts and derived metrics computed in Python)
  -> narration (LLM) streamed through output guardrails
  -> user
```

The LLM never talks to the database directly. It proposes a query, code decides whether that query is allowed to run, and code renders the trusted tables and charts that the narration is checked against.

## Production AI guardrails

### Query side (before anything executes)

| Guardrail | What it does | Where |
|---|---|---|
| Input validation | Rejects oversized input, zero-width characters, gibberish and prompt-injection patterns; rate limits per session, IP and globally | `backend/services/security.py`, pipeline step 1 |
| Field allowlist | Every field referenced by a generated query must be in `VALID_FIELDS`; unknown fields are rejected and fed back to the model for a retry | `backend/services/elasticsearch.py` |
| Write blocking | Generated queries containing `script`, `update`, `delete`, `index`, `create` or `reindex` are rejected (`script` is allowed only inside specific read-only pipeline aggregations) | `BLOCKED_DSL_KEYS` in `backend/services/elasticsearch.py` |
| Result-size cap | Caps documents returned per query | `MAX_RESULTS_SIZE` in `backend/config.py` |
| Syntax pre-check | Runs the query through the Elasticsearch `_validate/query` API before execution | `validate_query` in `backend/services/elasticsearch.py` |
| Read-only access | Queries execute with a read-only Elasticsearch key | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), Security Boundaries |
| Self-correction loop | On validation failure the error is sent back to the model, up to 3 attempts, then a graceful failure message | `backend/services/pipeline.py` |

Note: the architecture doc describes the allowlist as 37 fields. The current `VALID_FIELDS` set in `backend/services/elasticsearch.py` contains 45 entries, so the doc is stale on that count.

### Output side (before the answer reaches the user)

The streaming endpoint in `backend/routers/chat.py` filters tokens on their way out:

- **Sensitive-output scan** drops streamed tokens that match sensitive-content patterns (`security_service.scan_output`).
- **Banned-phrase and stale-value redaction** (`StreamRedactor`) rewrites disallowed phrasing and stale figures carried over from earlier turns.
- **Model-written table suppression** (`ModelTableSuppressor`) drops table lines the model writes itself unless they match the deterministically rendered table.
- **Absent-field guard** (`AbsentFieldGuard`) drops sentences claiming data for fields that are not present in the results.
- **Number grounding gate** (`NumberGroundingGate`) drops sentences containing dollar or percent figures that do not match the numbers in the rendered table or query results, within a set tolerance. It is enabled by the `number_grounding_gate_enabled` setting (default on) but only armed when `sentence_number_gate_enabled` is on (default off in `backend/config.py`).

After streaming, a second layer checks the completed answer:

- **Deterministic rendering.** Tables, charts and derived metrics are computed in Python from the query results, so the trusted numbers do not come from the model.
- **Narrator fabrication scrub** removes prose claims (rankings, ranges, bare quantities, leaders) that contradict the rendered table on buffered paths.
- **County and region guards** strip or reframe prose that names counties not present in the table, or regions the data cannot be filtered to.
- **Truth-set verification** (`render_truth_set.py`) flags counties named in prose that are not in the rendered result set.
- **Render contracts** (`backend/services/render_contracts/`) are a small invariant framework with three severities: `mutate` (fix the output, for example filter footers, banned phrases, prose numbers that disagree with the chart), `log` (record the failure), and `block`. Each invariant's severity can be overridden at runtime with an `EMERGENCY_PROMOTE_<NAME>` environment variable.

Honesty note: several of the post-stream checks (truth-set verification, honesty drift, prose precision) currently log findings, and render-contract mutations that are not pure appends correct the stored copy rather than the text already streamed. The live-stream filters in the router are the checks that act before the user sees the text.

## Verification

- **CI** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) byte-compiles the backend, runs the offline guardrail evals, builds the widget, and runs the Vitest widget tests on every push and pull request.
- **Widget tests** live in `widget/src/*.test.ts(x)` (Vitest) and `widget/e2e/` (Playwright). From a clean clone, `cd widget && npm install && npm test` runs the Vitest suite. Playwright e2e tests are still a separate local step (`npm run test:e2e`) and are not wired into CI.
- **Guardrail evals** live in [`backend/evals/`](backend/evals/README.md). The default path is offline and needs no API keys or Elasticsearch cluster. It checks the field allowlist, write-key blocking, result-size cap, input validation, output scanning, and the stream-side answer checks against the functions the pipeline already uses.
- **Demo queries** with expected answers are listed in [`docs/DEMO_QUERIES.md`](docs/DEMO_QUERIES.md).

## Running it

**Backend**
```bash
cd backend
pip install -r requirements.txt
cp .env.example .env      # fill in ES_HOST, ES_API_KEY, ANTHROPIC_API_KEY
python3 -m uvicorn main:app --host 0.0.0.0 --port 8000
```

**Widget**
```bash
cd widget
npm install
npm run dev          # dev server
npm run build        # builds dist/ (single IIFE bundle)
npm test             # Vitest unit tests
```

**Guardrail evals**
```bash
cd backend
pip install -r requirements.txt
PYTHONPATH=. python evals/run_guardrail_evals.py
```

Against an arbitrary index the pipeline will run, but it will not return meaningful answers without remapping the index and field names.

## Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): pipeline steps, model configuration, caching, security boundaries
- [`docs/DATA_DICTIONARY.md`](docs/DATA_DICTIONARY.md): expected index schema
- [`docs/DEMO_QUERIES.md`](docs/DEMO_QUERIES.md): example questions and expected answers
- [`docs/DECISION_WRITE_BLOCKING.md`](docs/DECISION_WRITE_BLOCKING.md): why generated write operations are rejected before execution
- [`docs/POSTMORTEM_EXPORT_BUTTON.md`](docs/POSTMORTEM_EXPORT_BUTTON.md): Export button regressions recorded in the widget source and tests
- [`backend/evals/README.md`](backend/evals/README.md): how to run the guardrail evals

## License

MIT. See [`LICENSE`](LICENSE).
