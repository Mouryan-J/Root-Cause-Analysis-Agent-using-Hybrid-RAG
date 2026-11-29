from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from rootcause.core.config import get_settings
from rootcause.core.logging import get_logger

log = get_logger(__name__)

_engine = None
_session_factory: async_sessionmaker[AsyncSession] | None = None

# Serializes schema setup when the API and the worker start at the same time:
# concurrent CREATE TABLE in Postgres can fail on its catalog's unique index.
SCHEMA_LOCK_ID = 727_101

# Columns added after a table first shipped. create_all() creates missing
# tables but never alters existing ones, so these keep older databases current.
# Each statement must be idempotent.
MIGRATIONS = (
    "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS retrieved_docs JSON",
    "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS visitor_hash VARCHAR(64)",
    "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS ip_hash VARCHAR(64)",
    "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS featured BOOLEAN NOT NULL DEFAULT false",
    "CREATE INDEX IF NOT EXISTS ix_incidents_visitor_hash ON incidents (visitor_hash)",
    "CREATE INDEX IF NOT EXISTS ix_incidents_ip_hash ON incidents (ip_hash)",
)


async def init_postgres() -> None:
    global _engine, _session_factory
    settings = get_settings()
    _engine = create_async_engine(settings.database_url, echo=False, pool_pre_ping=True)
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)

    from rootcause.db.models import Base

    async with _engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": SCHEMA_LOCK_ID})
        await conn.run_sync(Base.metadata.create_all)
        for statement in MIGRATIONS:
            await conn.execute(text(statement))

    log.info("postgres_ready")


async def close_postgres() -> None:
    global _engine
    if _engine:
        await _engine.dispose()
        log.info("postgres_closed")


@asynccontextmanager
async def get_session() -> AsyncIterator[AsyncSession]:
    if _session_factory is None:
        raise RuntimeError("PostgreSQL not initialized")
    async with _session_factory() as session:
        async with session.begin():
            yield session
