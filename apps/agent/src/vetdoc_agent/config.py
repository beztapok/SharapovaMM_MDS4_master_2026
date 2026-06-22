"""Agent runtime configuration.

Shared with Phase 1 backend via env_file (.env) so a single source of truth
exists for DB/Chroma/Bedrock credentials. Agent-specific settings have
``agent_`` prefix to avoid namespace collisions.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ── App ──────────────────────────────────────────────────────────────────
    app_env: str = "development"
    log_level: str = "INFO"
    agent_port: int = 8002

    # ── Shared infra (mirror backend Settings — same env var names) ──────────
    database_url: str = "postgresql+asyncpg://vetdoc:vetdoc@postgres:5432/vetdoc"
    database_url_sync: str = "postgresql+psycopg://vetdoc:vetdoc@postgres:5432/vetdoc"

    chroma_host: str = "chromadb"
    chroma_port: int = 8000
    chroma_collection: str = "vetdoc_staging"

    embedding_model: str = "intfloat/multilingual-e5-large"

    # ── Bedrock (LLM — closed by spec.md §6 Q2, confirmed by benchmark v2) ──
    aws_region: str = "us-east-1"
    # Haiku 4.5: best balance of cost ($2.69/mo at 100q/day), latency (p95 6.1s),
    # and FR-2 refusal quality. Inference profile prefix `us.` required by
    # Bedrock for all Anthropic models (CLAUDE.md pitfall documented).
    agent_llm_model_id: str = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    agent_llm_max_tokens: int = Field(default=1024, ge=64, le=4096)
    # Experiment fix (grounding-false-refusal): 0.0 for run-to-run
    # reproducibility. Non-zero temperature made the model's citation set
    # vary on identical input, which — combined with grounding validation —
    # turned borderline answers into nondeterministic refusals during the
    # live demo. Deterministic decoding makes the QA pass repeatable.
    agent_llm_temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    agent_llm_timeout_seconds: int = Field(default=60, ge=5, le=180)

    # ── Retrieval (spec.md FR-1) ─────────────────────────────────────────────
    agent_retrieval_k: int = Field(default=10, ge=1, le=50)
    agent_retrieval_fetch_k: int = Field(default=25, ge=1, le=100)
    agent_retrieval_mmr_lambda: float = Field(default=0.5, ge=0.0, le=1.0)

    # ── Conversational memory (spec.md §6 Q6) ────────────────────────────────
    # PostgresSaver checkpointer for LangGraph. Session TTL = 24h: a cron-job
    # outside this process cleans agent_sessions WHERE last_seen < NOW - 24h
    # and cascade-deletes agent_queries + LangGraph checkpoints.
    agent_session_ttl_hours: int = Field(default=24, ge=1, le=168)

    # ── Output language policy (spec.md FR-4) ────────────────────────────────
    # Default output language for non-UA, non-EN inputs (RU, PL, DE, etc.).
    # Closed set: only "uk" or "en" allowed — never "ru".
    agent_default_output_language: Literal["uk", "en"] = "uk"

    # ── Phase 3: Neo4j knowledge graph (spec.md FR-2) ────────────────────────
    neo4j_uri: str = "bolt://neo4j:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "vetdoc_neo4j_dev"
    neo4j_database: str = "neo4j"

    # Retrieval mode for /query — spec.md FR-3/FR-4. Closed set:
    #   "vector"  — Phase 2 baseline (MMR only)
    #   "graph"   — Cypher only (multi-hop)
    #   "hybrid"  — U-Retrieval (vector + graph union)
    # Default stays "vector" until Sprint 4 acceptance.
    agent_retrieval_mode: Literal["vector", "graph", "hybrid"] = "vector"

    # ── Phase 3: auto-tagger cost guard (spec.md NFR-2) ──────────────────────
    auto_tag_max_cost_usd: float = Field(default=5.0, ge=0.01, le=100.0)

    # ── Audit Wave 1 / C1 — low-confidence soft warning (spec.md §FR-2) ─────
    # mean(chunk.distance) > threshold → prepend localized warning banner to
    # the response. NOT a refusal — answer + citations still surfaced. Scale:
    # e5-large cosine distance (lower = more similar; corpus-typical median
    # ~0.42 on Sprint 7 parasitology corpus).
    agent_confidence_warn_threshold: float = Field(default=0.55, ge=0.0, le=2.0)


@lru_cache
def get_settings() -> AgentSettings:
    return AgentSettings()
