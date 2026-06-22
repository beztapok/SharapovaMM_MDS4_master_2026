from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # App
    app_env: str = "development"
    log_level: str = "INFO"

    # DB
    database_url: str = "postgresql+asyncpg://vetdoc:vetdoc@postgres:5432/vetdoc"
    database_url_sync: str = "postgresql+psycopg://vetdoc:vetdoc@postgres:5432/vetdoc"

    # Redis / Celery
    redis_url: str = "redis://redis:6379/0"
    celery_broker_url: str = "redis://redis:6379/1"
    celery_result_backend: str = "redis://redis:6379/2"

    # ChromaDB
    chroma_host: str = "chromadb"
    chroma_port: int = 8000
    chroma_collection: str = "vetdoc_staging"

    # Storage
    upload_dir: str = "/app/data/uploads"
    processed_dir: str = "/app/data/processed"

    # ML
    embedding_model: str = "intfloat/multilingual-e5-large"
    tesseract_langs: str = "eng+ukr"

    # Workflow
    chunking_sync_page_threshold: int = Field(default=50, ge=1)

    # Security / upload limits (OWASP A04 — Insecure Design defaults)
    # 200 MB matches nginx client_max_body_size; mismatch would cause confusing
    # 413 vs 422 errors at different layers.
    max_upload_bytes: int = Field(default=200 * 1024 * 1024, ge=1)

    # VLM (AWS Bedrock) — describes flowcharts/diagrams/microscopy that
    # Docling can't read. Off by default: stack runs fine without AWS creds.
    # Model chosen empirically (see test/vlm_benchmark): Gemma 3 27B beat
    # Haiku 4.5 on M. canis identification at 8.5× lower cost.
    vlm_enabled: bool = False
    vlm_model_id: str = "google.gemma-3-27b-it"
    # 2500 covers a typical decision_tree (~4 nodes + 4 outcomes ≈ 1500-2000
    # tokens). Narrative-only descriptions used 900 comfortably; the new
    # default keeps both fast and structured paths happy. Real-data validation
    # 2026-05-17 showed 900 caused Gemma to summarize instead of emit JSON.
    vlm_max_tokens: int = Field(default=2500, ge=100, le=4000)
    vlm_max_requests_per_doc: int = Field(default=200, ge=1)
    vlm_timeout_seconds: int = Field(default=30, ge=5, le=120)
    aws_region: str = "us-east-1"

    # Phase 5 LLM Curator (spec.md §FR-8 + §NFR-1).
    # Model + timeouts mirror Phase 2 agent settings so we don't have to
    # set two different env vars for the same Bedrock invocation profile.
    llm_curator_model_id: str = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    llm_curator_timeout_seconds: int = Field(default=30, ge=5, le=120)
    llm_curator_max_tokens: int = Field(default=4000, ge=500, le=8000)
    # Hard kill-switch: if False, parse_pdf does NOT trigger llm_curator
    # task at all (heuristic-only mode). Use for budget-constrained envs
    # or when Bedrock account is locked.
    llm_curator_enabled: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
