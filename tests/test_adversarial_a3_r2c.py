"""Displays, playlists and scripts at their edges: two displays set up from one home while the waiting list is full,
a playlist holding only a screen this server cannot fill, an edit's hidden fields, the installer's
notice, and what claude_telemetry.py prints. Each `control` passes beside the case it bounds."""

import re
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.db.database import async_session_maker
from app.services.core import device_core_service as device_core
from app.services.core.device_core_service import DeviceCoreService
from tests.conftest import signed_in_client
from tests.test_admin_device import API, config, display, settings_form
from tests.test_adversarial_api_v1_routers_device_router import at_address, bearer

ROOT = Path(__file__).resolve().parent.parent
CAP = 40


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        yield client


async def _register(address: str, mac: str) -> dict[str, str]:
    async with at_address(address) as c:
        answer = await c.post(
            f"{API}/register",
            json={
                "mac_address": mac,
                "hardware_model": "d1001",
                "firmware_version": "x",
            },
        )
    assert answer.status_code == 201, answer.text
    held: dict[str, str] = answer.json()["data"]
    return held


async def _poll(address: str, held: dict[str, str]) -> int:
    async with at_address(address) as c:
        answer = await c.get(
            f"{API}/{held['device_id']}/config", headers=bearer(held["api_key"])
        )
    return answer.status_code


@pytest.mark.parametrize(
    "homes",
    [
        pytest.param(["192.0.2.10"], id="control-one-display"),
        pytest.param(["192.0.2.10", "192.0.2.11"], id="control-two-addresses"),
        pytest.param(["192.0.2.10", "192.0.2.10"], id="two-behind-one-ipv4"),
        pytest.param(["2001:db8:1::a", "2001:db8:1::b"], id="two-in-one-ipv6-64"),
    ],
)
async def test_one_registration_does_not_push_out_a_second_display_of_one_home(
    real_commits: None, monkeypatch: pytest.MonkeyPatch, homes: list[str]
) -> None:
    """The list is full of a stranger's displays, one per address. The owner switches on one or
    two displays at home; the stranger then registers ONE more, not a full cap of them."""
    monkeypatch.setattr(device_core, "UNCLAIMED_KEPT", CAP)
    for n in range(CAP):
        await _register(f"198.51.100.{n + 1}", f"70:B8:F6:0A:00:{n:02X}")
    held = [
        await _register(address, f"70:B8:F6:DE:AD:{n:02X}")
        for n, address in enumerate(homes)
    ]
    assert [await _poll(a, h) for a, h in zip(homes, held, strict=True)] == [200] * len(
        homes
    )
    await _register("198.51.100.200", "70:B8:F6:0A:01:00")
    after = [await _poll(a, h) for a, h in zip(homes, held, strict=True)]
    assert after == [200] * len(homes), f"after one registration: {after}"
    async with async_session_maker() as s, s.begin():
        for h in held:
            assert await DeviceCoreService(s).claim(h["claim_code"], None)


@pytest.mark.parametrize(
    "pages", [["hosts", "clock"], ["hosts"]], ids=["control", "hosts-only"]
)
async def test_a_playlist_page_says_what_its_displays_show(
    admin: httpx.AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    pages: list[str],
) -> None:
    """With no InfluxDB, the screens a display is answered are the page's rows without the
    kept-but-not-shown note, or the page says the standard screens stand in."""
    device_id, auth = await display(admin, db)
    made = await admin.post(
        "/admin/playlists", data={"name": "wall", "page": pages, "rotate_seconds": "30"}
    )
    assert made.status_code == 303, made.text[:300]
    url = made.headers["location"].partition("?")[0]
    saved = await admin.post(
        f"/admin/devices/{device_id}",
        data=settings_form(playlist_id=url.rsplit("/", 1)[1]),
    )
    assert saved.status_code == 303, saved.text[:300]
    monkeypatch.setattr(settings, "influx", None)
    page = (await admin.get(url)).text
    rows = page.partition("data-spare")[0].split('data-screen="')[1:]
    shown = [
        r.partition('"')[0]
        for r in rows
        if "Kept in the playlist, but not shown" not in r
    ]
    answered = (await config(admin, device_id, auth)).json()["data"]["pages"]
    assert shown == answered or "standard screens" in page.lower(), (
        f"the page shows {shown}, the display {answered}"
    )


async def test_control_malformed_drawn_fields_never_fail_or_lose_the_admins_value(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    for drawn in ("", "80 ", "\u0000", "9" * 5000, "<b>"):
        form = settings_form(brightness_day="55") | {"drawn_brightness_day": drawn}
        saved = await admin.post(f"/admin/devices/{device_id}", data=form)
        assert saved.status_code == 303, (drawn[:9], saved.status_code)
        read = (await config(admin, device_id, auth)).json()["data"]
        assert read["brightness"]["day"] == 55
        refused = await admin.post(
            f"/admin/devices/{device_id}", data=form | {"name": "\u3164"}
        )
        assert refused.status_code == 422
        assert 'value="<b>"' not in refused.text


async def test_control_two_tabs_each_write_only_what_they_changed(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    page = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    drawn = dict(
        re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', page)
    )
    assert len(drawn) == 12
    for form in (settings_form(brightness_day="55"), settings_form(theme_pack="fjord")):
        saved = await admin.post(f"/admin/devices/{device_id}", data=form | drawn)
        assert saved.status_code == 303
    read = (await config(admin, device_id, auth)).json()["data"]
    assert read["brightness"]["day"] == 55 and read["theme"]["pack"] == "fjord"


def test_the_installers_failure_notice_goes_once_a_download_succeeds() -> None:
    """Read from the source (the image runs no JavaScript): the notice "Nothing was written to
    the display" is shown by a failed fetch, and must be hidden by some later path."""
    script = (ROOT / "app/static/js/install-no-erase.js").read_text()
    assert "notice.hidden = false" in script
    assert re.search(
        r"\.hidden = true|setAttribute\(.hidden|toggleAttribute", script
    ), "nothing in the script ever hides the notice again"


@pytest.mark.parametrize(
    ("option", "given"),
    [("--token-file", "FILE"), ("--token", "TOKEN")],
    ids=["control-token-file", "token-as-an-argument"],
)
def test_the_telemetry_script_never_prints_a_token_it_was_given(
    tmp_path: Path, option: str, given: str
) -> None:
    """`--token` is refused unread: argparse takes a prefix of an option for the option."""
    token = "s3cr3t" + "t" * 40
    short = tmp_path / "token"
    short.write_text(token + ",")  # refused before any request
    runner = tmp_path / "runner.py"
    runner.write_text(
        "import importlib.util, os, sys\n"
        "spec = importlib.util.spec_from_file_location('ct', "
        f"{str(ROOT / 'scripts/claude_telemetry.py')!r})\n"
        "ct = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(ct)\n"
        "os.geteuid = lambda: 0\n"
        "sys.exit(ct.main(sys.argv[1:]))\n"
    )
    value = str(short) if given == "FILE" else token
    done = subprocess.run(
        [sys.executable, str(runner), "set", "--endpoint", "https://x.invalid/a"]
        + [option, value],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode != 0
    printed = done.stdout + done.stderr
    assert token not in printed, printed[-300:]


@pytest.mark.parametrize("name", ["\u3164", "\U00013441"], ids=["control", "u13441"])
def test_a_blank_hieroglyph_is_no_name(name: str) -> None:
    """U+13441, EGYPTIAN HIEROGLYPH FULL BLANK: a letter (Lo) that draws nothing."""
    assert not device_core.is_device_name(name)
