"""Adversarial probes of LUXTOKENS-74 (the one shell, the fleet macros, /admin/components).

Each test states what an attacker or an honest mistake would do and asserts the safe outcome."""

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from tests.conftest import ADMIN_LOGIN, signed_in_client
from tests.test_admin_device import API, config, display

USERNAME = ADMIN_LOGIN[0]
SAME_SITE = {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"}


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


@dataclass
class Form:
    action: str
    fields: list[tuple[str, str]] = field(default_factory=list)
    text: str = ""


class Forms(HTMLParser):
    """Every form of a page, as a browser would submit it: its action and the successful
    controls (a checkbox or radio button only when checked, a select's selected option, else its
    first)."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[Form] = []
        self._select: str | None = None
        self._first: str | None = None
        self._chosen: str | None = None
        self._in_button = False
        self._closed = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag == "form":
            self.forms.append(Form(action=a.get("action", "")))
            self._closed = False
            return
        if not self.forms or self._closed:
            return
        fields = self.forms[-1].fields
        if (
            tag == "input" and "name" in a and "disabled" not in a
        ):  # a browser posts none
            if a.get("type", "text") in ("checkbox", "radio"):
                if "checked" in a:
                    fields.append((a["name"], a.get("value", "on")))
            else:
                fields.append((a["name"], a.get("value", "")))
        elif tag == "select":
            self._select, self._first, self._chosen = a.get("name"), None, None
        elif tag == "option" and self._select is not None:
            if self._first is None:
                self._first = a.get("value", "")
            if "selected" in a:
                self._chosen = a.get("value", "")
        elif tag == "button":
            self._in_button = True
            self.forms[-1].text += a.get("aria-label", "")  # an icon button's name

    def handle_endtag(self, tag: str) -> None:
        if tag == "select" and self._select is not None and self.forms:
            value = self._chosen if self._chosen is not None else self._first
            self.forms[-1].fields.append((self._select, value or ""))
            self._select = None
        elif tag == "button":
            self._in_button = False
        elif tag == "form":
            self._closed = True

    def handle_data(self, data: str) -> None:
        if self._in_button and self.forms and not self._closed:
            self.forms[-1].text += data.strip()


def forms_of(html: str) -> list[Form]:
    parser = Forms()
    parser.feed(html)
    return parser.forms


# ---- 1. security: the shell never shows the admin to a signed-out caller ---------------------


async def test_signed_out_login_page_carries_no_admin_name_links_or_sign_out(
    db: AsyncSession,
) -> None:
    async with signed_in_client(db):
        pass  # the admin exists, so /login answers (not /setup)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        page = await c.get("/login")
    assert page.status_code == 200
    assert "Sign out" not in page.text
    assert 'href="/admin/"' not in page.text
    assert USERNAME not in page.text


async def test_login_page_opened_with_a_live_cookie_still_has_no_shell(
    admin: httpx.AsyncClient,
) -> None:
    page = await admin.get("/login")
    assert page.status_code == 200
    assert "Sign out" not in page.text
    assert 'href="/admin/components"' not in page.text


async def test_components_needs_the_sign_in() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        page = await c.get("/admin/components")
    assert page.status_code in (302, 303)
    assert "/login" in page.headers["location"]


async def test_components_refuses_a_session_signed_out_on_the_server(
    admin: httpx.AsyncClient,
) -> None:
    ok = await admin.get("/admin/components")
    assert ok.status_code == 200 and "<h1>components</h1>" in ok.text  # control
    token = admin.cookies.get("__Host-session")
    out = await admin.post("/logout", headers=SAME_SITE)
    assert out.status_code in (302, 303)
    admin.cookies.clear()
    admin.cookies.set("__Host-session", str(token))
    again = await admin.get("/admin/components")
    assert again.status_code != 200
    assert "<h1>components</h1>" not in again.text
    assert USERNAME not in again.text


async def test_htmx_requests_to_shell_pages_do_not_500(
    admin: httpx.AsyncClient,
) -> None:
    for path in ("/admin/", "/admin/components", "/account/password"):
        hx = await admin.get(path, headers={"HX-Request": "true"})
        assert hx.status_code == 200, (path, hx.status_code)


async def test_the_shells_sign_out_form_posts_and_is_accepted(
    admin: httpx.AsyncClient,
) -> None:
    page = await admin.get("/admin/")
    sign_out = [f for f in forms_of(page.text) if f.text == "Sign out"]
    assert len(sign_out) == 1, [f.text for f in forms_of(page.text)]
    assert sign_out[0].action == str(app.url_path_for("auth.logout"))
    out = await admin.post(sign_out[0].action, headers=SAME_SITE)
    assert out.status_code in (302, 303), out.text
    after = await admin.get("/admin/")
    assert after.status_code in (302, 303)


async def test_a_cross_site_sign_out_is_refused(admin: httpx.AsyncClient) -> None:
    out = await admin.post(
        "/logout",
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert out.status_code == 403
    still = await admin.get("/admin/")
    assert still.status_code == 200


async def test_device_reported_strings_are_escaped_on_every_admin_page(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    evil = '"><img src=x onerror=alert(1)>'
    answer = await admin.post(
        f"{API}/register",
        json={
            "mac_address": "70:B8:F6:D0:00:0A",
            "hardware_model": "d1001",
            "firmware_version": evil,
        },
    )
    if answer.status_code != 201:
        # The API refuses the string at the door: nothing to render.
        assert answer.status_code in (400, 422), answer.text
        return
    device_id = answer.json()["data"]["device_id"]
    for path in ("/admin/", f"/admin/devices/{device_id}", "/admin/firmware"):
        page = await admin.get(path)
        assert page.status_code == 200, path
        assert "<img src=x" not in page.text, path


# ---- 2. data integrity: the rendered forms post what the server reads ------------------------


async def test_the_rendered_settings_form_posted_as_is_changes_nothing(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    before = (await config(admin, device_id, auth)).json()
    detail = f"/admin/devices/{device_id}"
    page = await admin.get(f"{detail}/edit")
    assert page.status_code == 200
    settings = [f for f in forms_of(page.text) if f.action == detail]
    assert len(settings) == 1, [f.action for f in forms_of(page.text)]
    saved = await admin.post(detail, data=dict(settings[0].fields), headers=SAME_SITE)
    assert saved.status_code in (200, 303), saved.text[:2000]
    if saved.status_code == 200:
        assert 'role="alert"' not in saved.text, saved.text[:4000]
    after = (await config(admin, device_id, auth)).json()
    before["data"].pop("server_time_utc", None)
    after["data"].pop("server_time_utc", None)
    assert after["data"] == before["data"]


async def test_the_claim_form_from_a_qr_link_carries_the_confirm_fields(
    admin: httpx.AsyncClient,
) -> None:
    page = await admin.get("/admin/devices/claim", params={"code": "ABC123"})
    assert page.status_code == 200
    names = [n for f in forms_of(page.text) for n, _ in f.fields]
    assert "claim_code" in names and "prefilled" in names
    assert 'name="code_confirmed"' in page.text


async def test_the_confirm_boxes_of_new_key_and_delete_start_unticked(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    page = await admin.get(f"/admin/devices/{device_id}")
    confirm_forms = [
        f for f in forms_of(page.text) if f.action.endswith(("/key", "/delete"))
    ]
    assert len(confirm_forms) == 2, [f.action for f in forms_of(page.text)]
    for f in confirm_forms:
        assert ("confirmed", "1") not in f.fields


async def test_an_error_page_rendered_through_the_context_processor_names_no_admin(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.views.admin_view_service import AdminViewService

    async def broken(self: AdminViewService, request: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(AdminViewService, "index_context", broken)
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        page = await client.get("/admin/")
    assert page.status_code == 500
    assert USERNAME not in page.text
