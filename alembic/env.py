"""Alembic's migration environment: the models' metadata, and the URL the caller gave or
DATABASE__URL.

A caller-supplied `sqlalchemy.url` (the test harness migrating its throwaway database) wins over
the settings, so a migration never lands on a database other than the one it was handed.
"""

import asyncio

from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from app.core.config import settings
from app.db.migration_locks import upgrade_with_short_locks
from app.models import Base

config = context.config
# The models package registers every table on Base.metadata when it is imported.
target_metadata = Base.metadata


def _get_url() -> str:
    """DATABASE__URL, for a bare `alembic upgrade head` (alembic.ini sets no URL)."""
    return settings.database.url.get_secret_value()


def run_migrations_offline() -> None:
    """Write the migration SQL without connecting."""
    url = config.get_main_option("sqlalchemy.url") or _get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Run the migrations on one connection, each lock wait short (app/db/migration_locks.py)."""

    def run() -> None:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            transaction_per_migration=True,
            compare_type=True,
            compare_server_default=True,
        )
        with context.begin_transaction():
            context.run_migrations()

    upgrade_with_short_locks(connection, run)


async def run_async_migrations() -> None:
    """Connect with the async driver and run the migrations."""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = (
        config.get_main_option("sqlalchemy.url") or _get_url()
    )
    connectable = async_engine_from_config(
        configuration, prefix="sqlalchemy.", poolclass=pool.NullPool
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """Run on the connection a caller passed, or on a new one."""
    connectable = config.attributes.get("connection", None)
    if connectable is not None:
        do_run_migrations(connectable)
    else:
        asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
