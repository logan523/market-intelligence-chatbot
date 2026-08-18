# Market Intelligence Chatbot

A natural-language analytics chatbot over a large real-estate / land-market
Elasticsearch dataset, with an embeddable React chat widget. Ask a question in
plain English; the system classifies intent, generates an Elasticsearch DSL
query, validates it against a field whitelist, executes it, and streams back a
formatted, grounded answer.

This repository is a **portfolio / reference implementation**. It demonstrates a
production-shaped NL→Elasticsearch pipeline with heavy correctness guardrails,
not a turnkey product — it expects your own Elasticsearch cluster, your own LLM
API key, and an index that matches the documented schema.

---

## What it does

- **Natural language → Elasticsearch DSL.** Users ask things like *"cheapest
  counties for land in Georgia"* or *"months of supply in a given county"*; the
  pipeline turns that into a validated aggregation query.
- **Grounded, streamed answers.** Results are rendered into tables and charts and
  narrated by an LLM that is constrained by a chain of validators so it can't
  fabricate numbers the data doesn't support.
- **Embeddable widget.** A self-contained React IIFE bundle mounts in a Shadow
  DOM on any page.

## Architecture

```
User → input validation → intent classification (LLM)
     → DSL generation (LLM) → field-whitelist validation
     → Elasticsearch execution → response streaming (LLM, SSE)
```

- **Backend:** Python / FastAPI. The pipeline lives in `backend/services/`
  (`pipeline.py` orchestrates; `claude.py` handles the LLM calls; `elasticsearch.py`
  executes and validates DSL; `prompts/` holds the system prompt).
- **Widget:** React / TypeScript, built to a single IIFE bundle with Vite.
- **Correctness layer:** a large set of deterministic validators and render
  contracts (`hallucination_validator`, `number_grounding_gate`, `honesty_gate`,
  `precision_contract`, the `render_contracts/` framework) that catch
  fabricated or inconsistent output before it reaches the user.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and
[`docs/DATA_DICTIONARY.md`](docs/DATA_DICTIONARY.md) for the full design and the
expected index schema.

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
npm run build        # → dist/ (single IIFE bundle)
```

You supply your own Elasticsearch cluster and LLM key via `backend/.env`
(see `backend/.env.example`). The pipeline expects an index whose fields match
`docs/DATA_DICTIONARY.md`; against an arbitrary index it will run but won't
return meaningful answers without remapping the index/field names.

## Correctness layer

The pipeline is wrapped in deterministic validators and render contracts that
catch fabricated or inconsistent output before it reaches the user — see
`backend/services/` (`hallucination_validator`, `number_grounding_gate`,
`honesty_gate`, `precision_contract`, and the `render_contracts/` framework).


## License

MIT — see [`LICENSE`](LICENSE).
