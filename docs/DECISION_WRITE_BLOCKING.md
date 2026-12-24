# Decision: reject generated write operations before execution

## Status

Accepted. This note records a decision that is already implemented in the
current code.

## Context

The assistant asks a language model to turn a plain-English question into an
Elasticsearch query. The model is treated as untrusted. A generated query can
name fields that are not in the schema, or it can include keys that modify
data.

The README states the query-side failure mode directly: the model can emit
operations that modify data. `docs/ARCHITECTURE.md` places query validation
between generation and execution, and it describes Elasticsearch execution as
using a read-only key.

## Decision

Generated queries are checked in process before they run.

`BLOCKED_DSL_KEYS` in `backend/services/elasticsearch.py` is
`script`, `update`, `delete`, `index`, `create`, and `reindex`.
`ElasticsearchService.validate_no_write_ops` walks the query and returns true
when any of those keys is present. `script` is allowed only when its immediate
parent is one of a small set of read-oriented keys, including `bucket_script`,
`bucket_selector`, `scripted_metric`, `script_metric`, and `script_score`.

`ChatPipeline._generate_with_correction` in `backend/services/pipeline.py`
calls that check on every generation attempt. If write keys are present, the
attempt is rejected with "Generated query contained write operations, which
are not allowed." The pipeline retries, then returns a failure message if it
cannot produce an allowed query.

A separate field allowlist rejects unknown field names. Result size is capped
by `enforce_size_cap`. Those checks limit what a read query can touch. The
write-key check is the control that keeps a generated query from asking the
cluster to change data.

## Why this is in application code

The architecture notes also say queries execute with a read-only Elasticsearch
key. That is a deployment control. This repository does not include cluster
roles or key configuration, so the public code cannot show that the key is
read-only. The in-process write-key check is visible here, runs without a
cluster, and fails closed on a blocked key even if a future key were broader
than intended.

## Consequences

- A generated query that contains a blocked key never reaches execution on
  that attempt.
- Some legitimate Elasticsearch features that use `script` outside the allowed
  parents are rejected. The code prefers that rejection over running an
  unreviewed script.
- Read queries still go through field allowlisting and size capping.
- Offline evals in `backend/evals/` cover the write-key check and the related
  query-side guards.

## Evidence

- `backend/services/elasticsearch.py`: `BLOCKED_DSL_KEYS`,
  `_SCRIPT_ALLOWED_PARENT_KEYS`, `validate_no_write_ops`
- `backend/services/pipeline.py`: `_generate_with_correction`
- `docs/ARCHITECTURE.md`: Pipeline Architecture, Security Boundaries
- `README.md`: Production AI guardrails
