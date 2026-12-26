"""Edge cases: an emoji joined to an arrow, the telemetry check on a
drop-in folder this user can list and not enter, the claim form's address in every way it is asked
for, an edit form refused with the playlist it chose gone, and a form with no theme choice. The tests
named control pass."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_logging import masked
from app.core.rate_limit import limiter
from tests.conftest import signed_in_client
from tests.test_admin_device import display, playlist_form
from tests.test_adversarial_a4_r2_admin import _open, _playlist, _stored

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "claude_telemetry.py"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        client.base_url = httpx.URL("https://localhost")
        yield client


# ---- names ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("joined", "apart"),
    [
        ("\U0001f642\u200d\u2195\ufe0f", "\U0001f642\u2195\ufe0f"),
        ("\U0001f642\u200d\u2194\ufe0f", "\U0001f642\u2194\ufe0f"),
    ],
    ids=["control-nodding", "shaking"],
)
async def test_a_head_and_an_arrow_are_not_the_emoji_they_join_into(
    admin: httpx.AsyncClient, joined: str, apart: str
) -> None:
    """Unicode's own joined emoji (15.1): U+2195 is a symbol (So), U+2194 a math one (Sm)."""
    for name in (joined, apart):
        made = await admin.post(
            "/admin/playlists", data=playlist_form(["now"], name=name)
        )
        assert made.status_code == 303, made.text.partition('role="alert"')[2][:160]


# ---- the edit form --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "brightness", ["80", "101"], ids=["control-alone", "with-typo"]
)
async def test_a_chosen_playlist_that_is_gone_is_said(
    admin: httpx.AsyncClient, db: AsyncSession, brightness: str
) -> None:
    """The playlist picked here is deleted in another tab before the save."""
    device_id, _ = await display(admin, db)
    chosen = await _playlist(admin, "chosen")
    form = await _open(admin, device_id)
    gone = await admin.post(
        f"/admin/playlists/{chosen}/delete", data={"confirmed": "1"}
    )
    assert gone.status_code == 303
    refused = await admin.post(
        f"/admin/devices/{device_id}",
        data=form | {"playlist_id": chosen, "brightness_day": brightness},
    )
    assert refused.status_code == 422
    assert "that playlist is not there any more" in refused.text


async def test_control_a_form_with_no_theme_choice_keeps_the_stored_one(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    await db.execute(
        text("UPDATE device SET theme_scheme = 'light', theme_pack = 'fjord'")
    )
    form = {
        k: v for k, v in (await _open(admin, device_id)).items() if "theme" not in k
    }
    url = f"/admin/devices/{device_id}"
    refused = await admin.post(url, data=form | {"brightness_day": "101"})
    assert refused.status_code == 422
    assert (await admin.post(url, data=form | {"name": "desk"})).status_code == 303
    now = await _stored(db, device_id)
    assert (now["name"], now["theme_pack"], now["theme_scheme"]) == (
        "desk",
        "fjord",
        "light",
    )


# ---- the claim form's address ---------------------------------------------------------------------


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}], ids=["page", "htmx"])
async def test_control_the_claim_checks_address_with_and_without_a_session(
    admin: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    path = "/admin/devices/claim/verify"
    page = await admin.get(path, headers=headers, follow_redirects=True)
    assert page.status_code == 200 and "came from a link" not in page.text
    coded = await admin.get("/admin/devices/claim/VERWFY", headers=headers)
    assert coded.status_code == 200 and 'value="VERWFY"' in coded.text
    admin.cookies.clear()
    out = await admin.get(path, headers=headers)
    assert out.status_code in (303, 401) and "claim_code" not in out.text


# ---- the telemetry check --------------------------------------------------------------------------

CHECK = """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("ct", sys.argv[1])
ct = importlib.util.module_from_spec(spec)
sys.modules["ct"] = ct
spec.loader.exec_module(ct)
ct.managed_path = lambda platform="": Path(sys.argv[2])
ct.probe = lambda endpoint, header: {"metrics": "200", "logs": "200"}
sys.exit(ct.main(["check"]))
"""


@pytest.mark.parametrize("mode", [0o000, 0o444], ids=["control-closed", "listed-only"])
def test_check_says_a_drop_in_it_cannot_read(mode: int) -> None:
    """As an ordinary user: a drop-in sends elsewhere, in a folder this user cannot enter."""
    root = Path(tempfile.mkdtemp())
    try:
        root.chmod(0o755)
        script = root / "claude_telemetry.py"
        shutil.copyfile(SCRIPT, script)
        path = root / "managed-settings.json"
        endpoint = "https://luxtokens.example.net/api/v1/otlp"
        env = {
            "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
            "OTEL_METRICS_EXPORTER": "otlp",
            "OTEL_LOGS_EXPORTER": "otlp",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint,
            "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization=Bearer {'t' * 40}",
            "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "delta",
            "OTEL_METRICS_INCLUDE_REPOSITORY": "true",
            "OTEL_RESOURCE_INCLUDE_HOST": "1",
        }
        path.write_text(json.dumps({"otelHeadersHelper": "", "env": env}))
        folder = path.with_suffix(".d")
        folder.mkdir()
        (folder / "10-other.json").write_text(
            json.dumps(
                {"env": {"OTEL_EXPORTER_OTLP_ENDPOINT": "https://other.example"}}
            )
        )
        folder.chmod(mode)
        ran = subprocess.run(
            [sys.executable, "-I", "-c", CHECK, str(script), str(path)],
            user=65534 if os.geteuid() == 0 else None,
            capture_output=True,
            text=True,
            check=False,
        )
        folder.chmod(0o755)
    finally:
        shutil.rmtree(root)
    assert "run with sudo" in ran.stdout, ran.stdout + ran.stderr
    assert ran.returncode == 1


# ---- the mask -------------------------------------------------------------------------------------


@pytest.mark.parametrize("sep", ["", " ", ",", "%20", "%2C", "%252C", "&", "%", "\\n"])
@pytest.mark.parametrize("at", ["@", "%40", "%2540", "%252540"])
def test_control_two_addresses_side_by_side_are_both_masked(at: str, sep: str) -> None:
    for name in ("owner", "o" * 64):
        said = masked(f"{sep}{name}{at}host.example.com{sep}second{at}x.example.org")
        assert name not in said and "second" not in said, said
