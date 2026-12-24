"""Copy the last N days of Claude Code usage from one store to another: prod's into dev's.

`make dev-sync DAYS=N` runs it per table, in dev's app container and prod's database container:

    dev:   python -m app.scripts.dev_sync export-sql --table claude_metric --days N
    prod:  psql, that statement, in a session that refuses any write
    dev:   python -m app.scripts.dev_sync import --table claude_metric --days N   (psql's output)

`export-sql` prints the COPY statement that writes the table's rows of the last N days (from the
data floor at the earliest) as a binary COPY stream; prod's psql runs it, so a prod that does not
carry this script yet can still be read. `import` stores that stream from stdin, skipping every
row the store already holds, so a re-run stores nothing twice, then refreshes the events' daily
rollup over the copied days (from the start of the first one). It refuses to run anywhere but
ENVIRONMENT=dev. N is 1 to 29, so that refresh stays inside the raw events' 30 days.

Only the statement goes to stdout: the process's own stdout (its log lines and the import's
counts) is moved to stderr before anything runs.
"""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import BinaryIO, TextIO
from zoneinfo import ZoneInfo

from app.core.app_logging import scrub
from app.core.config import settings
from app.core.logging_config import configure_logging
from app.crud import database_crud, telemetry_crud
from app.db.database import dispose_engine, get_db_context, get_engine
from app.services.core.usage_core_service import DATA_FLOOR

MAX_DAYS = 29
IMPORT_ENVIRONMENT = "dev"


def _days(text: str) -> int:
    try:
        days = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a whole number of days"
        ) from None
    if not 1 <= days <= MAX_DAYS:
        raise argparse.ArgumentTypeError(f"days must be 1 to {MAX_DAYS}, not {days}")
    return days


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.scripts.dev_sync")
    parser.add_argument("step", choices=("export-sql", "import"))
    parser.add_argument("--table", choices=telemetry_crud.SYNC_TABLES, required=True)
    parser.add_argument("--days", type=_days, required=True)
    return parser.parse_args(argv)


def window(days: int, now: datetime) -> tuple[datetime, datetime]:
    """The copied span, `[start, stop)`: the last `days` days, from the data floor at the
    earliest."""
    return max(now - timedelta(days=days), DATA_FLOOR), now


def rollup_start(start: datetime, zone: str) -> datetime:
    """The start of the day of `zone`, the rollup's, holding `start`: a refresh materializes only
    the days wholly inside its window."""
    local = start.astimezone(ZoneInfo(zone))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


async def run(
    args: argparse.Namespace, now: datetime, data_in: BinaryIO, out: TextIO
) -> int:
    start, stop = window(args.days, now)
    if args.step == "export-sql":
        dialect = get_engine().dialect
        out.write(
            telemetry_crud.export_statement(args.table, start, stop, dialect) + "\n"
        )
        return 0
    if settings.environment != IMPORT_ENVIRONMENT:
        print(
            f"REFUSING: import writes only to ENVIRONMENT={IMPORT_ENVIRONMENT}; this is"
            f" {settings.environment!r}",
            file=sys.stderr,
        )
        return 2
    async with get_db_context() as db:
        read, stored = await telemetry_crud.import_rows(db, args.table, data_in)
        zone = await database_crud.rollup_zone(db) or settings.default_timezone
    if args.table == "claude_event":
        async with get_engine().connect() as conn:
            auto = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await telemetry_crud.refresh_event_rollup(
                auto, rollup_start(start, zone), now
            )
    counts = {
        "table": args.table,
        "since": start.isoformat(),
        "read": read,
        "stored": stored,
    }
    print(json.dumps(counts), file=sys.stderr)
    return 0


async def main(argv: Sequence[str] | None, data_in: BinaryIO, out: TextIO) -> int:
    args = parse_args(argv)
    try:
        return await run(args, datetime.now(UTC), data_in, out)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    # The statement keeps the real stdout; everything else the process prints goes to stderr.
    statement_out = os.fdopen(os.dup(sys.stdout.fileno()), "w")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    configure_logging(
        service="luxtokens-dev-sync",
        version=settings.build_version,
        environment=settings.environment,
        redact=scrub,
    )
    code = asyncio.run(main(None, sys.stdin.buffer, statement_out))
    statement_out.close()
    sys.exit(code)
