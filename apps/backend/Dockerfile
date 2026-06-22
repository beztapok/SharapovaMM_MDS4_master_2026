# syntax=docker/dockerfile:1.7
# ─── base: системні залежності для Docling + Tesseract + pdftoppm ────────────
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PYTHONPATH=/app/src

RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        tesseract-ocr-eng \
        tesseract-ocr-ukr \
        poppler-utils \
        libgl1 \
        libglib2.0-0 \
        build-essential \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Встановлюємо uv (швидкий Python package manager)
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv

WORKDIR /app

# Кешований шар з залежностями (без коду проєкту)
COPY pyproject.toml uv.lock* ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-install-project --no-dev || uv sync --no-install-project

# Код проєкту окремим шаром
COPY src ./src
COPY alembic ./alembic
COPY alembic.ini ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-dev || uv sync

# ─── api: FastAPI ────────────────────────────────────────────────────────────
FROM base AS api
EXPOSE 8000
CMD ["uv", "run", "uvicorn", "vetdoc.main:app", "--host", "0.0.0.0", "--port", "8000"]

# ─── worker: Celery (черга задається в compose через --queues) ───────────────
FROM base AS worker
CMD ["uv", "run", "celery", "-A", "vetdoc.workers.celery_app", "worker", "--loglevel=INFO"]
