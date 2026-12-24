"""Print the displays' last crash and recent starts, as JSON: what the display agent decodes a
crash's addresses from, against the build that sent it (docs/API.md, "crash").

`make device-crashes ENV=prod|dev [DEVICE=<id>]` runs it in that stack's app container:

    python -m app.scripts.device_crashes [--device <id>]

For each display (or the one `--device` names), over the last 30 days: the newest crash a report
carried, with that report's firmware version, and the first report after each of its last 20
starts, with why it restarted. It only reads, in a transaction the server holds read-only. Only
the JSON goes to stdout: the process's own stdout (its log lines) is moved to stderr before
anything runs.
"""

import argparse
import asyncio
import os
import sys
import uuid
from collections.abc import Sequence
from typing import TextIO

from pydantic import TypeAdapter

from app.core.app_logging import scrub
from app.core.config import settings
from app.core.logging_config import configure_logging
from app.crud.telemetry_crud import read_only
from app.db.database import dispose_engine, get_db_context
from app.schemas.device_schema import DeviceCrashes
from app.services.core.device_core_service import DeviceCoreService

_REPORT = TypeAdapter(list[DeviceCrashes])


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.scripts.device_crashes")
    parser.add_argument("--device", type=uuid.UUID, default=None)
    return parser.parse_args(argv)


async def run(args: argparse.Namespace, out: TextIO) -> int:
    async with get_db_context() as db, read_only(db):
        found = await DeviceCoreService(db).crashes(args.device)
    if args.device is not None and not found:
        print(f"no display has the id {args.device}", file=sys.stderr)
        return 1
    out.write(_REPORT.dump_json(found, indent=2).decode() + "\n")
    return 0


async def main(argv: Sequence[str] | None, out: TextIO) -> int:
    args = parse_args(argv)
    try:
        return await run(args, out)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    # The JSON keeps the real stdout; everything else the process prints goes to stderr.
    report_out = os.fdopen(os.dup(sys.stdout.fileno()), "w")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    configure_logging(
        service="luxtokens-device-crashes",
        version=settings.build_version,
        environment=settings.environment,
        redact=scrub,
    )
    code = asyncio.run(main(None, report_out))
    report_out.close()
    sys.exit(code)
