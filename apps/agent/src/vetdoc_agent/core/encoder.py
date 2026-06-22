"""Embedding encoder — reuses Phase 1 e5-large via lazy import.

The agent MUST embed queries with the same model that Phase 1 used to
index passages — otherwise the vector space mismatches and retrieval
silently degrades. Phase 1 module is in `vetdoc.infrastructure.embedding`;
we import its `get_encoder` to share the singleton instance (and the
~1.2 GB model weight in HuggingFace cache, mounted in both containers).

E5 family prefix rules:
  - "passage: " for indexing (Phase 1 worker-embedding)
  - "query: "   for retrieval (Phase 2 agent — this module)
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def embed_query(text: str) -> list[float]:
    """Encode ONE query with the e5 "query: " prefix.

    Lazy import inside function — avoids loading 1.2 GB of weights at
    module-import time (which would slow agent startup tests and add to
    health-check timeout). The first call loads + caches; subsequent
    calls are fast.
    """
    from vetdoc.infrastructure.embedding.e5_encoder import get_encoder

    model = get_encoder()
    vec = model.encode(
        [f"query: {text}"],
        batch_size=1,
        normalize_embeddings=True,
        show_progress_bar=False,
        convert_to_numpy=True,
    )
    return vec[0].tolist()


def embed_queries(texts: list[str]) -> list[list[float]]:
    """Batch variant — used for benchmarks / tests, not hot path."""
    from vetdoc.infrastructure.embedding.e5_encoder import get_encoder

    model = get_encoder()
    vecs = model.encode(
        [f"query: {t}" for t in texts],
        batch_size=8,
        normalize_embeddings=True,
        show_progress_bar=False,
        convert_to_numpy=True,
    )
    return [v.tolist() for v in vecs]
