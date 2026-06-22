"""Sprint 0: Neo4j async driver wrapper.

Owns the singleton AsyncDriver for the Phase 3 knowledge graph. Two
operating modes for callers:

1. Long-lived agent runtime — `Neo4jClient` instance lives in
   ``app.state.neo4j`` (lifespan-managed). Each retrieval request opens
   a fresh ``AsyncSession``, runs Cypher, closes session.

2. CLI scripts (build_graph, auto_tag_relations) — construct an ad-hoc
   client, ``await client.close()`` on exit. Same code path.

NFR-6 (security): Cypher params MUST go through driver-level
parameterization (``$name`` placeholders), never f-string concat into
the query body. The ``execute`` helper enforces this — see test
``test_neo4j_client_params``.

Schema setup (constraints, indexes) is **owned by Phase 3** — we call
``ensure_constraints`` once on lifespan startup. Idempotent through
``CREATE ... IF NOT EXISTS``. Compare with Phase 2 PostgresSaver which
delegates schema to Alembic; here we keep it in-process because Neo4j
has no Alembic-equivalent and Cypher-shell migrations are heavier than
the 5 constraints we need.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from neo4j import AsyncDriver, AsyncGraphDatabase, AsyncSession
from neo4j.exceptions import ServiceUnavailable

from vetdoc_agent.config import get_settings

logger = logging.getLogger(__name__)


# Constraint + index Cypher applied once on lifespan startup. Phase 3
# graph topology — see plan.md §4.1. Each statement is idempotent.
_SCHEMA_STATEMENTS: tuple[str, ...] = (
    # Node uniqueness constraints (auto-creates lookup indexes)
    "CREATE CONSTRAINT drug_unique IF NOT EXISTS "
    "FOR (d:Drug) REQUIRE d.name_en IS UNIQUE",
    "CREATE CONSTRAINT condition_unique IF NOT EXISTS "
    "FOR (c:Condition) REQUIRE c.name_en IS UNIQUE",
    "CREATE CONSTRAINT species_unique IF NOT EXISTS "
    "FOR (s:Species) REQUIRE s.code IS UNIQUE",
    "CREATE CONSTRAINT topic_unique IF NOT EXISTS "
    "FOR (t:Topic) REQUIRE t.name IS UNIQUE",
    "CREATE CONSTRAINT chunk_unique IF NOT EXISTS "
    "FOR (c:Chunk) REQUIRE c.chunk_id IS UNIQUE",
    # Secondary lookup indexes used by graph_retriever Cypher
    "CREATE INDEX drug_name_uk IF NOT EXISTS FOR (d:Drug) ON (d.name_uk)",
    "CREATE INDEX chunk_doc IF NOT EXISTS FOR (c:Chunk) ON (c.document_id)",
)


class Neo4jClient:
    """Async wrapper over the official ``neo4j`` driver.

    Owns one driver instance. Sessions are obtained via the ``session``
    context manager. Methods accept Cypher with ``$param`` placeholders;
    string-concatenation into Cypher is forbidden and caught by tests.
    """

    def __init__(self, uri: str, user: str, password: str, database: str = "neo4j") -> None:
        self._uri = uri
        self._user = user
        self._password = password
        self._database = database
        self._driver: AsyncDriver | None = None

    async def connect(self) -> None:
        """Open the driver and verify connectivity. Idempotent."""
        if self._driver is not None:
            return
        self._driver = AsyncGraphDatabase.driver(
            self._uri,
            auth=(self._user, self._password),
            # Conservative pool — agent traffic is bursty, not heavy.
            max_connection_pool_size=20,
            connection_timeout=10.0,
        )
        # Force a real connection now so we fail fast at startup, not at
        # first query — same pattern as Postgres healthcheck in Phase 2.
        await self._driver.verify_connectivity()
        logger.info("Neo4j driver connected to %s", self._uri)

    async def close(self) -> None:
        if self._driver is None:
            return
        await self._driver.close()
        self._driver = None
        logger.info("Neo4j driver closed")

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Open a session bound to the configured database."""
        if self._driver is None:
            raise RuntimeError("Neo4jClient.connect() must be called before session()")
        async with self._driver.session(database=self._database) as session:
            yield session

    async def execute(
        self,
        cypher: str,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Run a single Cypher query and materialize all rows.

        ``params`` MUST be a dict; the driver substitutes ``$key``
        placeholders. Never interpolate user input into the ``cypher``
        string — that's how Cypher injection happens.
        """
        async with self.session() as session:
            result = await session.run(cypher, params or {})
            return [record.data() async for record in result]

    async def health(self) -> bool:
        """``RETURN 1`` round-trip — used by /api/agent/graph/health.

        Returns False (not raises) on any connectivity failure so the
        health endpoint can surface a degraded state without crashing
        the request.
        """
        if self._driver is None:
            return False
        try:
            rows = await self.execute("RETURN 1 AS ok")
            return bool(rows and rows[0].get("ok") == 1)
        except (ServiceUnavailable, OSError) as e:
            logger.warning("Neo4j health probe failed: %s", e)
            return False

    async def stats(self) -> dict[str, int]:
        """Cheap aggregate for /api/agent/graph/health.

        Returns ``{"nodes": N, "edges": M}``. Both 0 on empty graph
        — no error. Used by Sprint 0 endpoint and Sprint 6 ``graph_stats``.
        """
        rows = await self.execute(
            "MATCH (n) WITH count(n) AS nodes "
            "OPTIONAL MATCH ()-[r]->() RETURN nodes, count(r) AS edges"
        )
        if not rows:
            return {"nodes": 0, "edges": 0}
        return {"nodes": int(rows[0]["nodes"]), "edges": int(rows[0]["edges"])}

    async def ensure_constraints(self) -> None:
        """Apply Phase 3 schema (constraints + indexes). Idempotent."""
        for stmt in _SCHEMA_STATEMENTS:
            await self.execute(stmt)
        logger.info("Neo4j schema constraints + indexes ensured")


def build_client_from_settings() -> Neo4jClient:
    """Factory: read AgentSettings, return a not-yet-connected client.

    Caller is responsible for ``await client.connect()`` and
    ``await client.close()``.
    """
    settings = get_settings()
    return Neo4jClient(
        uri=settings.neo4j_uri,
        user=settings.neo4j_user,
        password=settings.neo4j_password,
        database=settings.neo4j_database,
    )


@asynccontextmanager
async def lifespan_neo4j() -> AsyncIterator[Neo4jClient]:
    """FastAPI lifespan context: open driver, ensure schema, yield client.

    Pattern matches ``lifespan_checkpointer`` (Phase 2). The agent
    main.py composes both into a single lifespan stack.
    """
    client = build_client_from_settings()
    await client.connect()
    try:
        await client.ensure_constraints()
        yield client
    finally:
        await client.close()
