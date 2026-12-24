"""Documented properties of the device API each pinned by a test: control characters of every
kind refused, a claimed device's own config carrying no code, a pending key reading none of the
device's cadence or rotation and marking nothing seen, the newest 20 errors kept, the unclaimed
prune's 7 days, a stored cadence of `true` not read as 1 s, a declared oversize body refused
before it is read, the config answer inside 8 KiB, and the device-name rule."""

import secrets
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import DevicePlaylist, DeviceTelemetry
from app.services.core.device_core_service import (
    DEFAULT_ROTATE_SECONDS,
    DeviceCoreService,
    is_device_name,
)
from tests.test_admin_device import raw_playlist

API = "/api/v1/devices"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


def body(mac: str) -> dict[str, str]:
    return {"mac_address": mac, "hardware_model": "d1001", "firmware_version": "0.1.0"}


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def register(client: httpx.AsyncClient, mac: str) -> dict[str, str]:
    answer = await client.post(f"{API}/register", json=body(mac))
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


async def claimed(
    client: httpx.AsyncClient, db: AsyncSession, mac: str
) -> dict[str, str]:
    data = await register(client, mac)
    assert await DeviceCoreService(db).claim(data["claim_code"], None) is not None
    return data


def garbage_key() -> str:
    return "ltd_" + secrets.token_urlsafe(32)


# --- a string holding a control character of any kind is refused (422) ---


@pytest.mark.parametrize("char", ["\u0085", "\u009b", "\u0080", "\u009f"])
async def test_a_c1_control_character_in_a_report_is_refused(
    client: httpx.AsyncClient, db: AsyncSession, char: str
) -> None:
    """U+0080-U+009F are control characters (Unicode Cc, str.isprintable() False, the same
    test the device name uses); docs/API.md says a string holding one is refused (422)."""
    device = await claimed(client, db, "70:B8:F6:4E:00:01")
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        json={"wake_reason": f"x{char}[2J"},
        headers=bearer(device["api_key"]),
    )
    stored = await db.scalars(select(DeviceTelemetry.wake_reason))
    assert answer.status_code == 422, (answer.status_code, list(stored))


async def test_control_a_c0_control_character_is_refused(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db, "70:B8:F6:4E:00:02")
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        json={"wake_reason": "x\u001b[2J"},
        headers=bearer(device["api_key"]),
    )
    assert answer.status_code == 422


@pytest.mark.parametrize("char", ["\u0085", "\u009b"])
async def test_a_c1_control_character_in_a_registration_is_refused(
    client: httpx.AsyncClient, char: str
) -> None:
    answer = await client.post(
        f"{API}/register",
        json={
            "mac_address": "70:B8:F6:4E:00:03",
            "hardware_model": "d1001",
            "firmware_version": f"1.0{char}",
        },
    )
    assert answer.status_code == 422, answer.text


async def test_a_claimed_devices_registration_does_not_replace_its_key(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """One row per MAC: a claimed device registering again keeps its id and its key."""
    first = await claimed(client, db, "70:B8:F6:4E:00:06")
    again = await register(client, "70:B8:F6:4E:00:06")
    assert again["device_id"] == first["device_id"]
    own = await client.get(
        f"{API}/{first['device_id']}/config", headers=bearer(first["api_key"])
    )
    assert own.status_code == 200 and own.json()["data"]["status"] == "active"


# --- the config, the pending key, telemetry, the prune and the body cap, as documented ---


async def test_a_claimed_devices_own_config_carries_no_code_expiry(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/API.md: `claim_code`, `claim_code_expires_at` (both only while `unclaimed`). A
    stranger's registration of an active device's MAC puts a code on its row; the device's
    own config must answer neither."""
    mac = "70:B8:F6:4E:00:11"
    device = await claimed(client, db, mac)
    await register(client, mac)
    answer = await client.get(
        f"{API}/{device['device_id']}/config", headers=bearer(device["api_key"])
    )
    data = answer.json()["data"]
    assert data["status"] == "active"
    assert data["claim_code"] is None
    assert data["claim_code_expires_at"] is None


async def test_more_than_20_errors_keep_the_newest_20(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/API.md: 'more than 20 errors keep the newest 20' (a device back from an outage
    sends its failed cycles oldest first). 25 errors: e5..e24 are stored, in order."""
    device = await claimed(client, db, "70:B8:F6:4E:00:12")
    errors = [{"code": f"e{n}", "detail": "x"} for n in range(25)]
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        json={"errors": errors},
        headers=bearer(device["api_key"]),
    )
    assert answer.status_code == 200, answer.text
    stored = await db.scalar(
        select(DeviceTelemetry.errors).where(
            DeviceTelemetry.device_id == uuid.UUID(device["device_id"])
        )
    )
    assert stored is not None
    assert [e["code"] for e in stored] == [f"e{n}" for n in range(5, 25)]


async def test_a_stored_cadence_of_true_is_not_one_second(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """device_core_service._page_seconds: 'the stored whole number of seconds in range, else
    the default'. A JSON `true` in page_seconds (a hand UPDATE, an admin form bug) is not a
    whole number of seconds: the page keeps its default (overview 30), never 1 s."""
    device = await claimed(client, db, "70:B8:F6:4E:00:13")
    await raw_playlist(
        db, device["device_id"], page_seconds="'{\"overview\": true}'::jsonb"
    )
    answer = await client.get(
        f"{API}/{device['device_id']}/config", headers=bearer(device["api_key"])
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["page_seconds"]["overview"] == 30


async def test_a_pending_keys_code_refresh_does_not_mark_the_device_seen(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/API.md: 'A stranger's registration changes nothing an admin has not approved.' A
    stranger who knows an offline claimed display's MAC registers it and refreshes the pending
    code: the display's last_seen_at (what the admin reads as 'alive') must not move."""
    from datetime import UTC, datetime, timedelta

    mac = "70:B8:F6:4E:00:17"
    device = await claimed(client, db, mac)
    long_ago = datetime.now(UTC) - timedelta(days=3)
    await db.execute(
        text("UPDATE device SET last_seen_at = :t WHERE id = :id"),
        {"t": long_ago, "id": uuid.UUID(device["device_id"])},
    )
    stranger = await register(client, mac)
    answer = await client.post(
        f"{API}/{device['device_id']}/refresh-claim-code",
        headers=bearer(stranger["api_key"]),
    )
    assert answer.status_code == 200, answer.text
    seen = await db.scalar(
        text("SELECT last_seen_at FROM device WHERE id = :id"),
        {"id": uuid.UUID(device["device_id"])},
    )
    assert seen == long_ago


async def test_a_declared_oversize_body_is_refused_before_it_is_read(
    client: httpx.AsyncClient,
) -> None:
    """docs/API.md: 'at most 16 KiB (413 CONTENT_TOO_LARGE beyond, before it is read)'. A
    request whose Content-Length declares more is refused from the header alone."""

    async def small() -> AsyncIterator[bytes]:
        yield b"{}"

    answer = await client.post(
        f"{API}/register",
        content=small(),
        headers={"Content-Type": "application/json", "Content-Length": "999999"},
    )
    assert answer.status_code == 413, answer.text


async def test_the_largest_config_answer_fits_8_kib(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/API.md: a name of 1 to 64 characters keeps the config answer inside 8 KiB. The
    widest name (64 four-byte characters) on every pack and scheme."""
    from app.services.core.device_core_service import palettes

    data = await register(client, "70:B8:F6:4E:00:18")
    name = "\U0001d54f" * 64
    assert await DeviceCoreService(db).claim(data["claim_code"], name) is not None
    biggest = 0
    for pack, scheme in palettes():
        await db.execute(
            text("UPDATE device SET theme_pack = :p, theme_scheme = :s WHERE id = :id"),
            {"p": pack, "s": scheme.value, "id": uuid.UUID(data["device_id"])},
        )
        answer = await client.get(
            f"{API}/{data['device_id']}/config", headers=bearer(data["api_key"])
        )
        assert answer.status_code == 200
        biggest = max(biggest, len(answer.content))
    assert biggest < 8192, biggest


async def test_a_pending_key_reads_no_cadence_or_rotation_of_the_device(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/API.md: a pending key's config has 'the default pages, cadence, brightness and
    theme and no name (none of the device's own settings)'. The admin's cadence and rotation
    must not reach a stranger who registered the MAC."""
    mac = "70:B8:F6:4E:00:19"
    device = await claimed(client, db, mac)
    shown = DevicePlaylist(
        name="kitchen",
        pages=["overview", "hosts"],
        page_seconds={"overview": 7, "hosts": 30},
        page_show_seconds={},
        rotate_seconds=45,
    )
    db.add(shown)
    await db.flush()
    await db.execute(
        text("UPDATE device SET playlist_id = :playlist WHERE id = :id"),
        {"playlist": shown.id, "id": uuid.UUID(device["device_id"])},
    )
    own = await client.get(
        f"{API}/{device['device_id']}/config", headers=bearer(device["api_key"])
    )
    assert own.json()["data"]["page_seconds"]["overview"] == 7
    assert own.json()["data"]["rotate_seconds"] == 45
    stranger = await register(client, mac)
    seen = (
        await client.get(
            f"{API}/{device['device_id']}/config", headers=bearer(stranger["api_key"])
        )
    ).json()["data"]
    assert seen["status"] == "unclaimed"
    assert seen["page_seconds"]["overview"] == 30
    assert seen["rotate_seconds"] == DEFAULT_ROTATE_SECONDS


async def test_an_unclaimed_device_heard_from_2_days_ago_is_kept(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/API.md: an unclaimed device is removed when 'not heard from ... for 7 days'. One
    heard from 2 days ago survives the next registration."""
    from datetime import UTC, datetime, timedelta

    waiting = await register(client, "70:B8:F6:4E:00:1A")
    await db.execute(
        text("UPDATE device SET last_seen_at = :t WHERE id = :id"),
        {
            "t": datetime.now(UTC) - timedelta(days=2),
            "id": uuid.UUID(waiting["device_id"]),
        },
    )
    await register(client, "70:B8:F6:4E:00:1B")
    answer = await client.get(
        f"{API}/{waiting['device_id']}/config", headers=bearer(waiting["api_key"])
    )
    assert answer.status_code == 200, answer.status_code


async def test_a_tab_in_a_report_is_refused(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/API.md: 'A string holding a control character ... is refused (422)'. A tab is
    one."""
    device = await claimed(client, db, "70:B8:F6:4E:00:1E")
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        json={"wake_reason": "timer\tx"},
        headers=bearer(device["api_key"]),
    )
    assert answer.status_code == 422, answer.status_code


@pytest.mark.parametrize("name", [" ", "desk ", "a​b", "‮desk", "\ud800", "\x85", "a b"])
def test_control_line_separators_zero_width_and_bidi_are_refused(name: str) -> None:
    assert not is_device_name(name)


@pytest.mark.parametrize("name", [" ", "   ", " " * 64])
def test_a_name_of_only_spaces_is_refused(name: str) -> None:
    """A name of spaces alone would be drawn as nothing: the firmware shows any non-empty name."""
    assert not is_device_name(name)


@pytest.mark.parametrize(
    "name", ["\U0001f469‍\U0001f4bb desk", "Ana’s \U0001f3f3️‍\U0001f308"]
)
def test_a_name_a_person_types_with_an_emoji_sequence_is_accepted(name: str) -> None:
    """Emoji sequences (person at a computer, rainbow flag) hold U+200D and U+FE0F, the format
    characters a name may carry."""
    assert is_device_name(name)
