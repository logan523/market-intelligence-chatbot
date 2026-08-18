# Architecture — Market Intelligence

## System Overview

Market Intelligence is a natural-language-to-Elasticsearch chatbot. It converts plain English questions about land properties into Elasticsearch DSL queries, executes them against a 28.5M-record index, and streams back conversational responses.

The system is composed of two main components:
- **Backend:** Python/FastAPI REST API with SSE streaming
- **Widget:** React/TypeScript chat UI compiled to a single IIFE bundle for WordPress embedding

---

## Pipeline Architecture

Every user message flows through a 6-step pipeline defined in `backend/services/pipeline.py`:

```
User Message
    |
    v
[Step 0] Session Validation
    |   - UUID format check
    |   - Output buffer reset
    v
[Step 1] Input Validation
    |   - Length check (500 chars max)
    |   - Zero-width character detection
    |   - Gibberish/spam detection
    |   - Prompt injection pattern matching
    |   - Fuzzy injection detection
    |   - Rate limit check (session + IP + global)
    v
[Cache Check] ---- HIT ----> Return cached response
    |
    MISS
    |
    v
[Step 2] Intent Classification (Claude Haiku)
    |   - answerable  --> continue to Step 3
    |   - ambiguous   --> return clarifying question
    |   - out_of_scope --> return scope message
    v
[Step 3] DSL Generation (Claude Sonnet)
    |   - System prompt with field schema + enum values
    |   - Conversation history (last 3 exchanges)
    |   - Tool-use constrained output
    |   - Self-correction loop (up to 3 attempts)
    v
[Step 4] Query Validation
    |   - Field whitelist check (37 valid fields)
    |   - Write operation blocking (6 blocked keys)
    |   - Size cap enforcement (max 50 docs)
    |   - ES _validate/query API pre-check
    v
[Step 5] Elasticsearch Execution
    |   - Query against market_research_index
    |   - Timeout: configurable (default 30s)
    v
[Step 6] Response Streaming (Claude Haiku)
        - ES results trimmed (10 hits max for prompt)
        - Aggregations passed in full
        - Token-by-token SSE streaming
        - Output scanning on each token
        - Response cached for future queries
        - Session history updated
```

---

## LLM Configuration

Market Intelligence uses two Claude models with different configurations for different tasks:

### Intent Classification (Step 2)
| Parameter | Value |
|-----------|-------|
| Model | `claude-haiku-4-5-20251001` |
| Max Tokens | 150 |
| Temperature | 0.1 |
| Purpose | Fast, cheap classification of user intent |

The classification prompt (`CLASSIFY_PROMPT`) asks Haiku to categorize the input as `answerable`, `ambiguous`, or `out_of_scope` and return structured JSON.

### DSL Generation (Step 3)
| Parameter | Value |
|-----------|-------|
| Model | `claude-sonnet-4-6` |
| Max Tokens | 2048 |
| Temperature | 0.1 |
| Tool Choice | Forced (`generate_elasticsearch_query`) |
| Purpose | Translate NL to Elasticsearch DSL |

The DSL prompt includes:
- Complete field schema with types and descriptions
- Runtime-injected enum values (property types, states)
- Date math rules for relative and absolute dates
- 10 few-shot examples covering common query patterns
- Conversation history for multi-turn context

### Response Formatting (Step 6)
| Parameter | Value |
|-----------|-------|
| Model | `claude-haiku-4-5-20251001` |
| Max Tokens | 2048 |
| Temperature | 0.2 |
| Streaming | Enabled (SSE) |
| Purpose | Convert raw ES results to conversational text |

Source of truth: `backend/services/claude.py::stream_formatted_response`.

Higher temperature than DSL generation (0.2 vs 0.1) allows slightly more natural
language in responses while DSL generation stays deterministic.

> **Corrected 8/1.** This table read `claude-sonnet-4-6` / 1024 / 0.4 — wrong on
> all three. The formatter has been Haiku since commit `2b87657` (Apr 7), which
> swapped the model inside an unrelated commit without mentioning it; this file
> has not been edited since Apr 3. Three separate audits on 8/1 each concluded
> "the formatter is Sonnet" from these docs and reasoned about latency and cost
> on that basis. Note that the formatter is the highest-volume model call in the
> pipeline, so "move it to Sonnet to match the docs" would be a ~3.75x cost
> increase on the call already identified as the biggest latency phase — the
> code is right and this table was wrong.

---

## Self-Correction Loop

If DSL generation or validation fails, the pipeline retries up to 3 times:

```
Attempt 1: Generate DSL
    |
    +--> Field validation fails ("invalid field: property_type")
    |
Attempt 2: Generate DSL (with error feedback)
    |    "Previous attempt failed: Invalid field names used: ['property_type'].
    |     Only use fields from the valid field list."
    |
    +--> ES _validate/query fails
    |
Attempt 3: Generate DSL (with new error feedback)
    |
    +--> Success --> Continue pipeline
         or
    +--> Final failure --> "I wasn't able to translate that into a query..."
```

The previous error message is injected into the next attempt's prompt, giving the LLM specific guidance on what to fix.

---

## Caching Architecture

Three cache layers, all backed by Redis with graceful degradation (works without Redis):

### Query Cache
- **Key:** SHA-256 hash of normalized query text
- **TTL:** Configurable (default 600s / 10 minutes)
- **Skip condition:** Time-relative queries (`last week`, `today`, `recent`, etc.)
- **Normalization:** Lowercase, whitespace-collapsed

### Session History
- **Key:** `session:{uuid}`
- **TTL:** 3600s (1 hour)
- **Max turns:** 10 (last 5 exchanges)
- **Used by:** DSL generation for multi-turn context

### Auth Cache
- **Key:** `auth:{cookie_hash}`
- **TTL:** Configurable (default 300s / 5 minutes)
- **Purpose:** Reduce WordPress REST API calls for cookie validation

---

## Widget Architecture

### Build System
The widget compiles to a single IIFE (Immediately Invoked Function Expression) JavaScript file using Vite. This produces `market-intelligence-chatbot.iife.js` — a self-contained bundle with zero external runtime dependencies.

### Shadow DOM
The widget mounts inside a Shadow DOM to prevent CSS conflicts with the host WordPress page. All styles are encapsulated within the shadow root.

### SSE Client
The `useChat` hook (`widget/src/hooks/useChat.ts`) manages the SSE connection:

```
POST /chat
    |
    v
SSE Stream:
    event: thinking    --> Show typing indicator
    event: querying    --> Show "searching" state
    event: token       --> Append to message bubble
    event: clarify     --> Show clarification question
    event: error       --> Show error message
    event: done        --> Finalize message
```

### Configuration
The widget reads configuration from `window.MarketChatbot`:

```javascript
window.MarketChatbot = {
  backendUrl: 'https://backend-url:8000',
  primaryColor: '#1a3a2a',
  widgetTitle: 'Market Intelligence',
  devMode: false
};
```

### Component Tree

```
main.tsx (IIFE entry, Shadow DOM mount)
  +-- Widget.tsx (root component, state management)
       +-- ChatPanel.tsx (message list, input field)
       |    +-- MessageBubble.tsx (markdown rendering)
       |    +-- TypingIndicator.tsx (loading animation)
       +-- PresetButtons.tsx (quick-action buttons)
```

---

## Error Handling & Graceful Degradation

| Failure | Behavior |
|---------|----------|
| Redis unavailable | All cache operations return `None`/empty; no sessions, no query cache, no auth cache. Pipeline continues without caching. |
| ES connection fails (dev mode) | Warning logged, backend starts without ES. Queries will fail at execution step. |
| ES connection fails (production) | Backend refuses to start (raises `RuntimeError`). |
| LLM classification parse error | Defaults to `answerable` intent to avoid blocking valid queries. |
| DSL generation fails 3x | Returns user-friendly error: "I wasn't able to translate that..." |
| ES query execution error | Returns: "I ran into an issue querying the database." |
| Sensitive output detected | Token silently dropped from SSE stream. |

---

## Security Boundaries

```
                    UNTRUSTED                      TRUSTED
                 +-------------+              +-----------------+
User Input ----->| Input       |--validated-->| Intent          |
                 | Validation  |              | Classification  |
                 +-------------+              +-----------------+
                                                     |
                                              +-----------------+
                                              | DSL Generation  |
                                              | (tool-use only) |
                                              +-----------------+
                                                     |
                                              +-----------------+
                                              | Query           |
                                              | Validation      |
                                              | (whitelist)     |
                                              +-----------------+
                                                     |
                                              +-----------------+
                                              | ES Execution    |
                                              | (read-only key) |
                                              +-----------------+
                                                     |
                 +-------------+              +-----------------+
SSE Stream <-----| Output      |<--scanned---| Response        |
                 | Scanning    |              | Streaming       |
                 +-------------+              +-----------------+
```

See security practices (see code) for the complete security audit.

---

## Environment Configuration

All configuration is managed via environment variables loaded through Pydantic Settings. See `backend/.env.example` for the complete list.

Key architectural decisions driven by configuration:
- `DEV_MODE`: Controls auth bypass, CORS policy, and ES failure tolerance
- `REDIS_URL`: Presence/absence determines caching behavior
- `MAX_RESULTS_SIZE`: Caps ES result size (default 50)
- `RATE_LIMIT_*`: Configurable per-session rate limits
