"""sentence-transformers wrapper for multilingual-e5-large.

E5 family expects an instructional prefix per the model card:
  - "passage: " for documents being indexed
  - "query: " for search queries

We are indexing chunks here, so all texts get the "passage: " prefix.
Phase 2 (RAG agent) will use the "query: " prefix when retrieving.

CPU-only by default (per ТЗ §0.5). On Apple Silicon outside Docker, MPS
can give 3-5× speedup; we don't enable it inside the container because
torch's MPS backend doesn't traverse the Linux container boundary.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache

from sentence_transformers import SentenceTransformer

from vetdoc.config import get_settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_encoder() -> SentenceTransformer:
    settings = get_settings()
    # Quiet HF tokenizers fork warning that pollutes Celery logs.
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    logger.info("loading embedding model: %s", settings.embedding_model)
    model = SentenceTransformer(settings.embedding_model, device="cpu")
    logger.info("embedding model ready (dim=%d)", model.get_sentence_embedding_dimension())
    return model


def embed_passages(texts: list[str], batch_size: int = 16) -> list[list[float]]:
    """Encode chunks for indexing. Returns list-of-list for ChromaDB upsert."""
    model = get_encoder()
    prefixed = [f"passage: {t}" for t in texts]
    vectors = model.encode(
        prefixed,
        batch_size=batch_size,
        normalize_embeddings=True,  # cosine similarity comes for free
        show_progress_bar=False,
        convert_to_numpy=True,
    )
    return [v.tolist() for v in vectors]
