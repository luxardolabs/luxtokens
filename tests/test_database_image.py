"""The database every stack runs is one pinned public image, and it behaves as the app expects."""

import re
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

ROOT = Path(__file__).resolve().parent.parent
IMAGE = re.compile(r"timescale/timescaledb:\d+\.\d+\.\d+-pg\d+")


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _service(name: str) -> str:
    """A compose service's own block."""
    return re.split(r"\n  \S|\n\S", _read("compose.yml").split(f"\n  {name}:\n")[1])[0]


def test_the_stacks_the_suite_and_the_schema_check_run_one_public_image() -> None:
    """Anyone can pull it, and what is tested is what runs."""
    images = {
        re.findall(r"^    image: (\S+)$", _service(service), re.MULTILINE)[0]
        for service in ("db", "timescaledb-test")
    }
    images |= set(re.findall(r"^DBV_PG_IMAGE\s*:=\s*(\S+)$", _read("Makefile"), re.M))
    assert len(images) == 1 and IMAGE.fullmatch(*images), images
    # make screens starts its own from the same setting.
    assert "DB_IMAGE=$(call sq,$(DBV_PG_IMAGE))" in _read("Makefile")


def test_the_database_neither_takes_the_machines_memory_nor_reports_home() -> None:
    db = _service("db")
    assert 'NO_TS_TUNE: "true"' in db
    assert "timescaledb.telemetry_level=off" in db


async def test_every_job_finds_a_worker_when_all_come_due_at_once(
    db: AsyncSession,
) -> None:
    """A job that finds none is marked failed and waits for its next turn."""
    jobs, parallel = (
        await db.execute(
            text(
                "SELECT boot_val::int, (SELECT boot_val::int FROM pg_settings"
                " WHERE name = 'max_parallel_workers')"
                " FROM pg_settings WHERE name = 'timescaledb.max_background_workers'"
            )
        )
    ).one()
    workers = re.findall(r"max_worker_processes=(\d+)", _service("db"))
    assert len(workers) == 1 and int(workers[0]) >= jobs + parallel + 3


async def test_the_running_database_is_the_pinned_one(db: AsyncSession) -> None:
    version, telemetry = (
        await db.execute(
            text(
                "SELECT extversion, current_setting('timescaledb.telemetry_level')"
                " FROM pg_extension WHERE extname = 'timescaledb'"
            )
        )
    ).one()
    assert f"timescale/timescaledb:{version}-pg18" in _service("db")
    assert telemetry == "off"


def test_the_app_reaches_its_database_by_address_on_a_network_of_their_own() -> None:
    """The app joins the edge, where any container can claim the name `db` and be handed the
    connection, its password included."""
    for service in ("app-dev", "app"):
        block = _service(service)
        assert "DATABASE__URL: *database-url" in block, service
        assert "luxtokens_front:\n        ipv4_address: 172.28.57.11" in block, service
    assert "ipv4_address: 172.28.57.12" in _service("db")
    url = re.search(r'&database-url "([^"]+)"', _read("compose.yml"))
    assert url is not None and url[1].endswith("@172.28.57.12:5432/luxtokens")
