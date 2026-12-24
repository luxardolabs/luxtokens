"""The clock at its edges: midnight, noon, the day boundary and both Chicago DST changes in both
forms; every hour's 12-hour name; each hour-map label once per form; a malformed clock value is
refused, never a 500; migration 005 round-trips on a 24-hour row; the CHECK refuses a dirty
value."""

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.services.views.chart_view_service import ChartViewService, hour12
from app.web.templates import templates
from tests.conftest import signed_in_client
from tests.test_admin_device import config, display, row, settings_form
from tests.test_admin_device_screen_rows import _alembic


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


def clock(at: datetime | None) -> tuple[str, str]:
    html = templates.env.from_string(
        '{% from "macros/ui.html" import clock_time %}{{ clock_time(at, "America/Chicago") }}'
    ).render(at=at)
    twelve = html.split('<span class="clock-12">')[1].split("</span>")[0]
    twentyfour = html.split('<span class="clock-24">')[1].split("</span>")[0]
    return twelve, twentyfour


@pytest.mark.parametrize(
    ("at", "want"),
    [
        (
            datetime(2026, 12, 5, 6, 0, tzinfo=UTC),
            ("12:00 AM", "00:00"),
        ),  # midnight CST
        (datetime(2026, 12, 5, 18, 0, tzinfo=UTC), ("12:00 PM", "12:00")),  # noon CST
        (
            datetime(2026, 12, 6, 5, 59, tzinfo=UTC),
            ("11:59 PM", "23:59"),
        ),  # day boundary
        (
            datetime(2026, 3, 8, 7, 59, tzinfo=UTC),
            ("1:59 AM", "01:59"),
        ),  # before spring fwd
        (
            datetime(2026, 3, 8, 8, 0, tzinfo=UTC),
            ("3:00 AM", "03:00"),
        ),  # after spring fwd
        (datetime(2026, 11, 1, 6, 30, tzinfo=UTC), ("1:30 AM", "01:30")),  # CDT 1:30
        (datetime(2026, 11, 1, 7, 30, tzinfo=UTC), ("1:30 AM", "01:30")),  # CST 1:30
        (datetime(2026, 7, 1, 17, 0, tzinfo=UTC), ("12:00 PM", "12:00")),  # noon CDT
        (None, ("--", "--")),
    ],
)
def test_adv3_clock_time_edges(at: datetime | None, want: tuple[str, str]) -> None:
    assert clock(at) == want


def test_adv3_hour12_every_hour() -> None:
    got = [hour12(h) for h in range(24)]
    assert got[0] == "12 AM" and got[11] == "11 AM" and got[12] == "12 PM"
    assert got[13] == "1 PM" and got[23] == "11 PM"
    heat = ChartViewService.hour_grid({}, "usd")
    assert len({c.label12 for c in heat.cells}) == 7 * 24


def test_adv3_heatmap_draws_each_hour_label_once_per_form() -> None:
    heat = ChartViewService.hour_grid({(0, 0): 1.0}, "usd")
    html = templates.env.from_string(
        '{% from "macros/ui.html" import heatmap %}{{ heatmap(m) }}'
    ).render(m=heat)
    assert html.count('class="heat-label clock-12"') == 8
    assert html.count('class="heat-label clock-24"') == 8
    assert "<title>Mon 12 AM (00:00):" in html


@pytest.mark.parametrize("value", ["", "24H", " 24h", "24", "twelve", "12h\n"])
async def test_adv3_odd_clock_values_are_422_never_500(
    admin: httpx.AsyncClient, db: AsyncSession, value: str
) -> None:
    device_id, _ = await display(admin, db)
    answer = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(time_format=value)
    )
    assert answer.status_code == 422, answer.status_code
    device = await row(db, device_id)
    assert device is not None and device.time_format == "12h"


async def test_adv3_control_24h_is_stored(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    answer = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(time_format="24h")
    )
    assert answer.status_code == 303
    assert (await config(admin, device_id, auth)).json()["data"]["time_format"] == "24h"


async def test_adv3_form_without_the_field_is_not_a_500(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    answer = await admin.post(f"/admin/devices/{device_id}", data=settings_form())
    assert answer.status_code == 303


async def test_adv3_unclaimed_display_reads_12h(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db, claim=False)
    answer = await config(admin, device_id, auth)
    assert answer.status_code == 200
    assert answer.json()["data"]["time_format"] == "12h"


async def test_adv3_migration_005_round_trips_on_a_24h_row(db: AsyncSession) -> None:
    device_id = str(uuid.uuid4())
    await db.execute(
        text(
            """INSERT INTO device (id, mac_address, hardware_model, status, api_key_prefix,
        api_key_hash, brightness_day, brightness_night, night_start_hour, night_end_hour,
        theme_pack, theme_scheme, auto_update, time_format)
        VALUES (:id, '70:B8:F6:AD:00:03', 'd1001', 'active', :prefix, 'h',
        80, 20, 22, 7, 'ember', 'dark', true, '24h')"""
        ),
        {"id": device_id, "prefix": f"adv3{device_id[:8]}"},
    )
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "004_device_screens")
    await conn.run_sync(_alembic, "upgrade", "head")
    got = await db.execute(
        text("SELECT time_format FROM device WHERE id = :id"), {"id": device_id}
    )
    assert got.scalar() == "12h"
    ck = await db.execute(
        text(
            "SELECT count(*) FROM pg_constraint WHERE conname = 'ck_device_time_format'"
        )
    )
    assert ck.scalar() == 1


async def test_adv3_check_refuses_a_dirty_value(db: AsyncSession) -> None:
    device_id = str(uuid.uuid4())
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            await db.execute(
                text(
                    """INSERT INTO device (id, mac_address, hardware_model, status,
                api_key_prefix, api_key_hash, brightness_day, brightness_night,
                night_start_hour, night_end_hour, theme_pack, theme_scheme, auto_update,
                time_format)
                VALUES (:id, '70:B8:F6:AD:00:04', 'd1001', 'active', :prefix, 'h',
                80, 20, 22, 7, 'ember', 'dark', true, '24H')"""
                ),
                {"id": device_id, "prefix": f"adv3{device_id[:8]}"},
            )
