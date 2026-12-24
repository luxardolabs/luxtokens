"""The TimescaleDB engine and the sessions every write and read runs in.

`get_db()` owns a request's transaction: it commits when the request's work returns and rolls
back when it raises, so no layer above calls `commit()` or `rollback()`. `get_db_context()` is
the same for work outside a request (the scripts in app/scripts/).
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings

# Created at import and connected on first use: a process that never touches the database never
# opens a connection.
_engine = create_async_engine(
    settings.database.url.get_secret_value(),
    pool_size=settings.database.pool_size,
    max_overflow=settings.database.max_overflow,
    pool_timeout=settings.database.pool_timeout,
    pool_recycle=settings.database.pool_recycle,
    pool_pre_ping=True,
    # A failed statement's error (logged with its traceback) leaves out the values it bound:
    # a device's claim code and key hash, a session's attributes.
    hide_parameters=True,
    connect_args={
        "server_settings": {"application_name": settings.database.application_name},
        "command_timeout": settings.database.command_timeout,
    },
)

async_session_maker = async_sessionmaker(
    _engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
)


def get_engine() -> AsyncEngine:
    """The process's one engine."""
    return _engine


async def get_db() -> AsyncGenerator[AsyncSession]:
    """FastAPI dependency: one session per request, committed on success, rolled back on error."""
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def get_db_context() -> AsyncGenerator[AsyncSession]:
    """One session outside a request, committed when the block ends, rolled back if it raises."""
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def dispose_engine() -> None:
    """Close every pooled connection (the app's shutdown)."""
    await _engine.dispose()
