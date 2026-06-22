"""ChromaDB client wrapper.

Phase 1 uses the HTTP client to talk to the chromadb container. Collection
is created on demand if it doesn't exist; we do not delete collections from
this code path (manual ops only — too easy to wipe production by accident).
"""

from __future__ import annotations

import logging
from functools import lru_cache

import chromadb
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection

from vetdoc.config import get_settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_client() -> ClientAPI:
    settings = get_settings()
    logger.info(
        "connecting to ChromaDB at %s:%d", settings.chroma_host, settings.chroma_port
    )
    return chromadb.HttpClient(
        host=settings.chroma_host,
        port=settings.chroma_port,
    )


def get_collection(name: str | None = None) -> Collection:
    settings = get_settings()
    client = get_client()
    coll_name = name or settings.chroma_collection
    return client.get_or_create_collection(
        name=coll_name,
        metadata={"hnsw:space": "cosine"},
    )
