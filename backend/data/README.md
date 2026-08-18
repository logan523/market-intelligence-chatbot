# backend/data/

This directory is **mounted as a persistent Docker volume** in production
(see the Dockerfile → `volumes: backend_data:/app/data`, added Phase 28c
so `chatbot.db` conversation history survives deploys).

## DO NOT add new static files here.

The volume preserves whatever was in `/app/data` on the **first boot** of
each deploy environment. After that, new files committed to this directory
in subsequent image builds are **MASKED at runtime** — the running app sees
the volume's old contents, not the fresh image's.

We learned this the hard way:

- **Phase 21.C** added `knowledge_base.md` here. The new file was invisible
  to the live bot because the volume on the existing deploy didn't have it.
- The recovery attempt disturbed `chatbot.db`, briefly damaging conversation
  history.
- **Phase 28d** moved `knowledge_base.md` to `backend/prompts/knowledge_base.md`
  (inside the Python package, bundled with code, not masked by any volume).

## Where to put new static files

| Kind | Goes here |
|---|---|
| Prompts, knowledge text, anything Python imports | `backend/prompts/` |
| Test fixtures (JSON, CSV) | `the data files` |
| Reference data files used at runtime | `backend/prompts/` or a new `backend/static/` directory |

Static files belong **inside the Python package**, where they ship as code
on every deploy, not as volume-mounted data.

## What lives in this directory now

Only files that existed at Phase 28c volume creation time, which fall into
two categories:

**Image-bundled static data** (explicit `COPY` in the Dockerfile, verified
by SHA256 against `MANIFEST.sha256`):
- `us_counties.csv` — FIPS lookup table, ~3,200 counties
- `canonical_counties.json` — startup-assertion ground truth
- `MANIFEST.sha256` — checksum manifest for the above two

Adding a new file here means updating `MANIFEST.sha256` AND accepting that
existing deploys won't see the new file until the volume is wiped.
**Don't.** Use one of the alternative locations above instead.

**Runtime state** (in the volume, not in the image):
- `chatbot.db` (+ `-shm`, `-wal`) — SQLite conversation history
- `course_summaries/`, `course_transcripts/`, `course_videos/` — distillation source material from an internal script (kept here so it lives across course-ingestion runs, never read by the running bot)

If you need to ship a new file to existing prod deploys, talk to whoever
owns the deploy pipeline about wiping & re-initializing `backend_data`
(plan a maintenance window — it WILL temporarily lose chat history unless
you snapshot first).
