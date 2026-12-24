"""The claim page (docs/ADMIN.md, "Claiming a display"): a display's QR code opens
/admin/devices/claim?code=…; signed out, the sign-in returns there with the code; a code from a
link is confirmed against the screen before it is checked; step 2 shows what the display reports
and takes a name; the claim turns it active and the device list names it."""

from collections.abc import AsyncIterator, Iterator
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device
from app.models.enum_model import DeviceStatus
from tests.conftest import ADMIN_LOGIN, signed_in_client

CLAIM = "/admin/devices/claim"
VERIFY = "/admin/devices/claim/verify"
MAC = "70:B8:F6:C1:A1:01"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def register(client: httpx.AsyncClient, mac: str = MAC) -> dict[str, str]:
    answer = await client.post(
        "/api/v1/devices/register",
        json={
            "mac_address": mac,
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


async def device(db: AsyncSession, mac: str = MAC) -> Device:
    found = await db.scalar(
        select(Device)
        .where(Device.mac_address == mac)
        .execution_options(populate_existing=True)
    )
    assert found is not None
    return found


async def test_the_qr_link_signed_out_signs_in_and_returns_to_the_claim_page_with_its_code(
    db: AsyncSession,
) -> None:
    async with signed_in_client(db) as admin_client:
        await register(
            admin_client
        )  # the admin exists; this client's cookie is not used
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost"
    ) as phone:
        # A display's QR code holds the code in the path: the session gate sends the page's
        # path to sign in and no query (a URL can hold a token).
        gate = await phone.get(f"{CLAIM}/abc123?token=secret")
        assert gate.status_code == 303
        location = urlsplit(gate.headers["location"])
        assert location.path == "/login"
        assert parse_qs(location.query) == {"next_path": [f"{CLAIM}/abc123"]}

        page = await phone.get(gate.headers["location"])
        assert f'name="next_path" value="{CLAIM}/abc123"' in page.text

        username, password = ADMIN_LOGIN
        signed_in = await phone.post(
            "/login",
            data={
                "login": username,
                "password": password,
                "next_path": f"{CLAIM}/abc123",
            },
        )
        assert signed_in.status_code == 303
        assert signed_in.headers["location"] == f"{CLAIM}/abc123"
        phone.cookies.set("__Host-session", signed_in.cookies["__Host-session"])
        claim_page = await phone.get(signed_in.headers["location"])
        assert claim_page.status_code == 200
        assert 'value="ABC123"' in claim_page.text


async def test_a_next_off_this_site_signs_in_to_the_usage_page(
    db: AsyncSession,
) -> None:
    async with signed_in_client(db):
        pass
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        username, password = ADMIN_LOGIN
        for hostile in ("//evil.example/x", "https://evil.example", "/\\evil.example"):
            answer = await c.post(
                "/login",
                data={"login": username, "password": password, "next_path": hostile},
            )
            assert answer.status_code == 303
            assert answer.headers["location"] == "/", hostile
            page = await c.get("/login", params={"next_path": hostile})
            assert 'name="next_path" value=""' in page.text, hostile


async def test_a_code_from_the_link_is_prefilled_and_must_be_confirmed_first(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    code = (await register(admin))["claim_code"]
    page = await admin.get(f"{CLAIM}?code={code.lower()}")
    assert page.status_code == 200
    assert f'value="{code}"' in page.text
    assert 'name="prefilled"' in page.text and 'name="code_confirmed"' in page.text

    unconfirmed = await admin.post(VERIFY, data={"claim_code": code, "prefilled": "1"})
    assert unconfirmed.status_code == 422
    assert "tick the box" in unconfirmed.text
    assert MAC not in unconfirmed.text  # nothing about the display before the confirm


async def test_step_two_shows_what_the_display_reports_and_the_link_warning(
    admin: httpx.AsyncClient,
) -> None:
    code = (await register(admin))["claim_code"]
    found = await admin.post(
        VERIFY, data={"claim_code": code, "prefilled": "1", "code_confirmed": "1"}
    )
    assert found.status_code == 200
    assert MAC in found.text and "fw-1" in found.text and "D1001" in found.text
    assert "came from a link" in found.text
    assert f'name="claim_code" value="{code}"' in found.text

    typed = await admin.post(VERIFY, data={"claim_code": f" {code.lower()} "})
    assert typed.status_code == 200
    assert "came from a link" not in typed.text


async def test_an_unknown_or_short_code_says_so_and_shows_nothing(
    admin: httpx.AsyncClient,
) -> None:
    await register(admin)
    unknown = await admin.post(VERIFY, data={"claim_code": "ZZZZZZ"})
    assert unknown.status_code == 404
    assert "No display is showing that code" in unknown.text
    assert MAC not in unknown.text
    short = await admin.post(VERIFY, data={"claim_code": "AB"})
    assert short.status_code == 422


async def test_claiming_turns_it_active_names_it_and_the_list_says_so(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    code = (await register(admin))["claim_code"]
    done = await admin.post(CLAIM, data={"claim_code": code, "name": "  desk  "})
    assert done.status_code == 303
    row = await device(db)
    assert row.status is DeviceStatus.ACTIVE
    assert row.name == "desk"
    assert row.claim_code is None
    assert done.headers["location"] == f"/admin/?claimed={row.id}"

    listing = await admin.get(done.headers["location"])
    assert "Claimed desk" in listing.text

    again = await admin.post(CLAIM, data={"claim_code": code, "name": "desk"})
    assert again.status_code == 404  # a code is spent by its claim


async def test_a_name_the_display_cannot_carry_is_refused_and_claims_nothing(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    code = (await register(admin))["claim_code"]
    refused = await admin.post(CLAIM, data={"claim_code": code, "name": "x" * 65})
    assert refused.status_code == 422
    assert "1 to 64 characters" in refused.text
    assert (await device(db)).status is DeviceStatus.UNCLAIMED


async def test_the_claim_steps_share_one_rate_limit(admin: httpx.AsyncClient) -> None:
    await register(admin)
    answers = [
        (await admin.post(VERIFY, data={"claim_code": "ZZZZZZ"})).status_code
        for _ in range(6)
    ] + [
        (await admin.post(CLAIM, data={"claim_code": "ZZZZZZ"})).status_code
        for _ in range(6)
    ]
    assert answers[:10] == [404] * 6 + [404] * 4
    assert answers[10:] == [429, 429]


async def test_the_claim_page_needs_a_sign_in_for_every_step(db: AsyncSession) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        for method, path in (("GET", CLAIM), ("POST", VERIFY), ("POST", CLAIM)):
            answer = await c.request(method, path, data={"claim_code": "ABCDEF"})
            if method == "GET":
                assert answer.status_code == 303, (method, path)
                assert urlsplit(answer.headers["location"]).path == "/login"
            else:
                assert answer.status_code == 401, (method, path)


async def test_both_steps_are_one_admin_card_in_a_centred_column(
    admin: httpx.AsyncClient,
) -> None:
    """The claim page is drawn as the other single-purpose pages are (docs/DESIGN.md §10): each
    step a section card (its icon, title and subtitle), in one card's width centred on the page,
    not a bare field at the left."""
    code = (await register(admin))["claim_code"]
    steps = {
        "Step 1": await admin.get(CLAIM),
        "Step 2": await admin.post(VERIFY, data={"claim_code": code}),
    }
    for title, page in steps.items():
        assert page.status_code == 200, title
        assert 'class="claim single-card' in page.text, title
        assert f">{title}</h3>" in page.text, title
        assert "rounded-xl border border-solid" in page.text, title  # section_card
    assert "Display found" in steps["Step 2"].text
