FROM python:3.12-slim

# Phase 21.B Step 2 (5/10) — install curl for the HEALTHCHECK below.
# Without curl, `HEALTHCHECK CMD curl -f ...` exits non-zero immediately
# and the container reports "unhealthy" even when /health is fine.
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Phase 21.B Step 2 (5/10) — explicit COPY of immutable static-data files
# as their OWN layer, BEFORE the broader `COPY . .` step. Then verify
# their SHA256 against the committed manifest. If a stale layer cache or
# partial COPY ever produces wrong bytes, this step fails the build —
# stale-data-on-prod CAN'T silently ship.
#
# We list each file explicitly (not `COPY data/ ./data/`) because data/
# also contains mutable SQLite files (chatbot.db*) which are
# .dockerignored — keeping the COPY argument list narrow makes the
# Docker cache-invalidation reason about exactly what we care about.
COPY data/us_counties.csv data/canonical_counties.json data/MANIFEST.sha256 ./data/
RUN cd data && sha256sum -c MANIFEST.sha256

COPY . .

RUN adduser --disabled-password --gecos '' appuser
USER appuser

# Phase 21.B Step 2 (5/10) — surface broken deploys via the Docker
# healthcheck. /health now reports `startup_assertions` (lifespan
# refused to start if any critical assertion failed, so reaching this
# endpoint at all means critical assertions passed). Container
# orchestrators (Docker, k8s) flip the container to "unhealthy"
# when this fails 3 consecutive times, surfacing the failed deploy
# beyond just `docker ps` showing "running."
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -f http://localhost:8000/health || exit 1

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
