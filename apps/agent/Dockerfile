# syntax=docker/dockerfile:1.7
# VetDoc Agent — Phase 2 Agentic RAG service.
#
# Build context must be ./apps (parent dir) so we can pull BOTH:
#   - agent/  (this service)
#   - backend/ (vetdoc package — editable local-path dependency)
# See docker-compose.yml `build.context: ./apps`.
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PYTHONPATH=/app/agent/src:/app/backend/src

# Minimal apt: no OCR / poppler / libgl (agent doesn't parse). build-essential
# kept for any C-extension wheel that needs compilation (chromadb, langgraph
# checkpoint backends).
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv

WORKDIR /app/agent

# ── Layer 1: backend (vetdoc) package — needed for editable install resolve ─
# uv reads ../backend/pyproject.toml to validate the [tool.uv.sources] dep.
# We copy only pyproject + src skeleton; the real backend source is bind-
# mounted in dev (see docker-compose.override.yml).
COPY backend/pyproject.toml /app/backend/pyproject.toml
COPY backend/src /app/backend/src

# ── Layer 2: agent deps (cached) ─────────────────────────────────────────────
COPY agent/pyproject.toml agent/uv.lock* ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-install-project --no-dev || uv sync --no-install-project

# ── Layer 3: agent source + alembic ──────────────────────────────────────────
COPY agent/src ./src
COPY agent/alembic ./alembic
COPY agent/alembic.ini ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-dev || uv sync

# ─── api: FastAPI ────────────────────────────────────────────────────────────
FROM base AS api
EXPOSE 8002
CMD ["uv", "run", "uvicorn", "vetdoc_agent.main:app", "--host", "0.0.0.0", "--port", "8002"]
