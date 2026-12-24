"""Print the displays' latest frame timings per screen, as JSON: what the D1001's bench is
calibrated against (firmware/d1001/DESIGN.md).

`make device-frames ENV=prod|dev [DEVICE=<id>] [FW=<version>]` runs it in that stack's app
container:

    python -m app.scripts.device_frames [--device <id>] [--firmware <version>]

For each display (or the one `--device` names), the newest timings of each screen from its reports
of `--firmware`, or of the build it runs now, over the last 30 days. It only reads, in a
transaction the server holds read-only. Only the JSON goes to stdout: the process's own stdout
(its log lines) is moved to stderr before anything runs.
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
from app.schemas.device_schema import DevicePageFrames
from app.services.core.device_core_service import DeviceCoreService

_REPORT = TypeAdapter(list[DevicePageFrames])


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.scripts.device_frames")
    parser.add_argument("--device", type=uuid.UUID, default=None)
    parser.add_argument("--firmware", default=None)
    return parser.parse_args(argv)


async def run(args: argparse.Namespace, out: TextIO) -> int:
    async with get_db_context() as db, read_only(db):
        found = await DeviceCoreService(db).page_frames(args.device, args.firmware)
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
        service="luxtokens-device-frames",
        version=settings.build_version,
        environment=settings.environment,
        redact=scrub,
    )
    code = asyncio.run(main(None, report_out))
    report_out.close()
    sys.exit(code)
