"""The clock: 12-hour (AM/PM, the default) or 24-hour.

On the web it is the reader's display setting (display.js, `data-clock`): every time is drawn in
both forms and the setting shows one, so a choice applies at once, htmx refreshes included. On a
D1001 it is the display's own setting (its admin page), sent in /config as `time_format`."""

import re
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.services.views.chart_view_service import ChartViewService
from app.web.templates import templates
from tests.conftest import signed_in_client
from tests.test_admin_device import config, display, row, settings_form

DISPLAY_JS = (
    Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "display.js"
)
APP_CSS = Path(__file__).resolve().parents[1] / "app" / "static" / "css" / "input.css"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


def render(source: str, **context: object) -> str:
    return templates.env.from_string(source).render(**context)


# ---- the web ---------------------------------------------------------------------------------


def test_a_time_is_drawn_in_both_forms_in_the_display_zone() -> None:
    at = datetime(2026, 12, 5, 20, 30, tzinfo=UTC)  # 14:30 in Chicago
    html = render(
        '{% from "macros/ui.html" import clock_time %}{{ clock_time(at, tz) }}',
        at=at,
        tz="America/Chicago",
    )
    assert '<span class="clock-12">2:30 PM</span>' in html
    assert '<span class="clock-24">14:30</span>' in html


def test_twelve_hour_is_the_default_and_the_menu_offers_both() -> None:
    js = DISPLAY_JS.read_text()
    assert re.search(r'clock:\s*\["12h",\s*"24h"\]', js)
    assert "root.dataset.clock = current.clock" in js
    links = {"groups": {"footer": ()}}
    menu = render('{% include "partials/settings.html" %}', navigation=links)
    assert 'data-display="clock" data-value="12h"' in menu
    assert 'data-display="clock" data-value="24h"' in menu


def test_the_stylesheet_shows_one_form_for_each_choice() -> None:
    css = APP_CSS.read_text()
    assert ':root[data-clock="24h"] .clock-12' in css
    assert ':root:not([data-clock="24h"]) .clock-24' in css


def test_the_hour_map_labels_its_hours_both_ways() -> None:
    heat = ChartViewService.hour_grid({(0, 14): 5.0}, "usd")
    labels = {label.text: label.text12 for label in heat.col_labels}
    assert labels["00"] == "12a" and labels["12"] == "12p" and labels["21"] == "9p"
    cell = next(c for c in heat.cells if c.label == "Mon 14:00")
    assert cell.label12 == "Mon 2 PM (14:00)"


# ---- the D1001 -------------------------------------------------------------------------------


async def test_a_display_shows_twelve_hour_time_until_set_otherwise(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["time_format"] == "12h"
    saved = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(time_format="24h")
    )
    assert saved.status_code == 303
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["time_format"] == "24h"
    page = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    assert '<option value="24h" selected>' in page


async def test_an_unknown_clock_is_refused_and_changes_nothing(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    refused = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(time_format="36h")
    )
    assert refused.status_code == 422
    device = await row(db, device_id)
    assert device is not None and device.time_format == "12h"


async def test_a_pending_key_reads_the_default_clock(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    form = settings_form(time_format="24h")
    assert (
        await admin.post(f"/admin/devices/{device_id}", data=form)
    ).status_code == 303
    again = await admin.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:D0:00:01",
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    pending = {"Authorization": f"Bearer {again.json()['data']['api_key']}"}
    assert (await config(admin, device_id, pending)).json()["data"][
        "time_format"
    ] == "12h"
