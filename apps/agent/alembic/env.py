"""Alembic env for the agent — same Postgres as Phase 1, separate revisions.

Agent owns ONLY agent_sessions + agent_queries. Phase 1 tables (chunks,
parse_pages, etc.) are managed by apps/backend/alembic and MUST NOT be
touched here — that's why target_metadata is the agent's Base, not a
union.

Sync driver (psycopg) per Phase 1 convention — DATABASE_URL_SYNC env var.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from vetdoc_agent.config import get_settings
from vetdoc_agent.infrastructure.db.models import Base as AgentBase

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.database_url_sync)

# Only agent-owned tables — autogenerate will skip everything else.
target_metadata = AgentBase.metadata


def include_object(object, name, type_, reflected, compare_to):
    """Limit autogenerate to agent_* tables so we don't accidentally
    propose dropping Phase 1 tables when running --autogenerate."""
    if type_ == "table" and not name.startswith("agent_"):
        return False
    return True


# Critical: agent uses its own version-tracking table. Phase 1 backend
# owns `alembic_version`; if both wrote to it, alembic would refuse to
# upgrade because the revisions from the OTHER project would be unknown.
AGENT_VERSION_TABLE = "alembic_version_agent"


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
        version_table=AGENT_VERSION_TABLE,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            version_table=AGENT_VERSION_TABLE,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
