# Guardrail evals

This directory holds a runnable eval set for the chatbot guardrails that the
backend already implements.

The default path is offline. It imports the same functions the pipeline uses
and checks field allowlists, write-key blocking, result-size capping, input
validation, rate limits, output scanning, number grounding, model-written table
suppression, absent-field claims, and banned-phrase rewriting.

No Elasticsearch cluster, LLM API key, or other secret is required for the
offline path.

## Run

From `backend/`:

```bash
pip install -r requirements.txt
PYTHONPATH=. python evals/run_guardrail_evals.py
PYTHONPATH=. python -m pytest evals/test_guardrail_evals.py
```

Optional live check, only when `ES_HOST` and `ES_API_KEY` are already set:

```bash
PYTHONPATH=. python evals/run_guardrail_evals.py --live
```

If those variables are missing, `--live` skips the Elasticsearch
`_validate/query` call and still runs the offline cases.

## What this set does not cover

- Intent classification, query generation, and narration. Those steps call a
  live model.
- Elasticsearch `_validate/query` on the default path. That call needs a
  cluster.
- Whether a deployed Elasticsearch API key is actually read-only. The
  architecture notes describe a read-only key. This repository does not contain
  cluster IAM configuration.
