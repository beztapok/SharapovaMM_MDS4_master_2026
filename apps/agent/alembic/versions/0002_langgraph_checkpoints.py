"""langgraph checkpoint tables (Sprint 6 — PostgresSaver memory)

Revision ID: 0002_langgraph_checkpoints
Revises: 0001_agent_queries
Create Date: 2026-05-18

Sprint 6 of Phase 2 introduces conversational memory via LangGraph's
PostgresSaver checkpointer. Instead of calling `await saver.setup()` at
runtime (which auto-creates tables but has no rollback), we mirror the
exact schema from `langgraph.checkpoint.postgres.base.MIGRATIONS` here so
Alembic owns the schema. Captured from
langgraph-checkpoint-postgres==3.1.0.

If the upstream MIGRATIONS list grows in a future bump, append a NEW
Alembic revision rather than editing this one (CLAUDE.md §11 — never
edit a shipped migration).

Two pitfalls handled:
  * CONCURRENTLY indexes from the upstream list are downgraded to plain
    indexes because Alembic wraps everything in a transaction. The
    tables are empty at migration time so a non-concurrent index is
    cheap and identical functionally.
  * `task_path` column (upstream migration #9) folded into the initial
    CREATE TABLE for checkpoint_writes so we don't need an ALTER step.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0002_langgraph_checkpoints"
down_revision: Union[str, None] = "0001_agent_queries"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS checkpoint_migrations (
            v INTEGER PRIMARY KEY
        );
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS checkpoints (
            thread_id TEXT NOT NULL,
            checkpoint_ns TEXT NOT NULL DEFAULT '',
            checkpoint_id TEXT NOT NULL,
            parent_checkpoint_id TEXT,
            type TEXT,
            checkpoint JSONB NOT NULL,
            metadata JSONB NOT NULL DEFAULT '{}',
            PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
        );
        """
    )

    # NOTE: blob column is NULLable here (upstream migration #4 drops the
    # NOT NULL); folded into initial DDL.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS checkpoint_blobs (
            thread_id TEXT NOT NULL,
            checkpoint_ns TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL,
            version TEXT NOT NULL,
            type TEXT NOT NULL,
            blob BYTEA,
            PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
        );
        """
    )

    # NOTE: task_path column from upstream migration #9 folded in here.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS checkpoint_writes (
            thread_id TEXT NOT NULL,
            checkpoint_ns TEXT NOT NULL DEFAULT '',
            checkpoint_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            idx INTEGER NOT NULL,
            channel TEXT NOT NULL,
            type TEXT,
            blob BYTEA NOT NULL,
            task_path TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
        );
        """
    )

    # CONCURRENTLY removed — Alembic runs inside a transaction. Tables
    # are empty at create time, so a plain index is functionally identical.
    op.execute(
        "CREATE INDEX IF NOT EXISTS checkpoints_thread_id_idx "
        "ON checkpoints(thread_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS checkpoint_blobs_thread_id_idx "
        "ON checkpoint_blobs(thread_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS checkpoint_writes_thread_id_idx "
        "ON checkpoint_writes(thread_id);"
    )

    # Seed migrations bookkeeping so PostgresSaver.setup() sees its work
    # as already done (it inspects checkpoint_migrations).
    op.execute(
        "INSERT INTO checkpoint_migrations (v) "
        "SELECT g.v FROM generate_series(0, 9) AS g(v) "
        "ON CONFLICT DO NOTHING;"
    )


def downgrade() -> None:
    # Order matters — drop checkpoint_writes first (no FK but keep
    # symmetry with upgrade).
    op.execute("DROP TABLE IF EXISTS checkpoint_writes;")
    op.execute("DROP TABLE IF EXISTS checkpoint_blobs;")
    op.execute("DROP TABLE IF EXISTS checkpoints;")
    op.execute("DROP TABLE IF EXISTS checkpoint_migrations;")
