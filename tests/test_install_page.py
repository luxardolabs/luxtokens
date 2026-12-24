"""The install page (docs/ADMIN.md, "Installing a display"): luxwx's flash page. Two plain paths
over the same USB cable: Install (flash this server's firmware) and Troubleshoot (connect and
open the installer's live Logs & Console); the build it flashes beside them; and the installer's
pop-up drawn in the theme's colors."""

import re
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.models.enum_model import HardwareModel
from app.services.core.install_core_service import OWN_FIRMWARE_NAMES
from tests.conftest import signed_in_client
from tests.test_firmware import build

NEW = "2026.12.5+bbbbbbb"
FACTORY = b"\xff" * 0x2000 + b"\xe9" + b"\0" * 64
INPUT_CSS = (
    Path(__file__).resolve().parent.parent / "app" / "static" / "css" / "input.css"
).read_text()


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def firmware_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    return tmp_path


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        client.base_url = httpx.URL("https://localhost")
        yield client


async def test_install_and_troubleshoot_are_two_plain_paths(
    admin: httpx.AsyncClient, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW, factory=FACTORY)
    page = (await admin.get("/admin/install")).text
    assert ">Install</h3>" in page and ">Logs</h3>" in page
    # Both open the installer on this server's build: one to flash it, one to connect only.
    manifest = f'manifest="/admin/install/d1001/{NEW}/manifest.json"'
    assert page.count(manifest) == 2
    assert re.search(r'slot="activate"[^>]*>[\s\S]{0,3000}?Install firmware', page)
    assert re.search(
        r'slot="activate"[^>]*>[\s\S]{0,3000}?Connect', page
    )  # Change Wi-Fi
    # Logs watches the log on the page itself (static/js/usb-logs.js), not in the
    # installer: its handshake restarts the display.
    assert "data-usb-logs-start" in page and "Watch logs" in page
    assert 'src="/static/js/usb-logs.js' in page
    # The build it flashes, and the address it writes into the display.
    assert NEW in page and "https://localhost" in page
    # Each fallback says what to do: another browser, or the https address.
    assert "Chrome or Edge" in page and "https" in page


USB_LOGS_JS = (
    Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "usb-logs.js"
).read_text()


def test_watching_the_log_opens_the_port_as_esphome_web_does() -> None:
    """ESPHome Web (esphome/dashboard src/logs-target, src/logs-webserial) opens the port at
    115200 and reads it, with no Improv handshake and no signal change on open, so the display
    keeps running; its Reset Device pulses RTS with DTR low."""
    assert "port.open({ baudRate: 115200, bufferSize: 8192 })" in USB_LOGS_JS
    # Nothing of the installer's (its Improv handshake is what restarts the display).
    assert "import " not in USB_LOGS_JS and "ewt-install-dialog" not in USB_LOGS_JS
    opened = USB_LOGS_JS.index("await port.open(")
    reset = USB_LOGS_JS.index('reset.addEventListener("click"')
    assert (
        "setSignals" not in USB_LOGS_JS[:reset]
    )  # nothing toggled before Reset device
    assert opened < reset
    pulse = USB_LOGS_JS[reset:]
    assert pulse.index("dataTerminalReady: false, requestToSend: true") < pulse.index(
        "dataTerminalReady: false, requestToSend: false"
    )
    # No inline <style>: the site's style policy (security_headers) would drop it.
    assert "<style" not in USB_LOGS_JS


def test_the_installers_pop_up_is_drawn_in_the_themes_colors() -> None:
    rule = re.search(r"ewt-install-dialog\s*\{([^}]*)\}", INPUT_CSS)
    assert rule, "no rule for the installer's pop-up"
    body = rule.group(1)
    for prop in (
        "--md-sys-color-surface",
        "--md-sys-color-on-surface",
        "--md-sys-color-primary",
        "--md-sys-color-on-primary",
        "--mdc-theme-primary",
    ):
        assert re.search(rf"{prop}\s*:\s*var\(--", body), prop
    assert not re.search(
        r"#[0-9a-fA-F]{3,8}\b", body
    )  # every color is a theme variable


STATIC_JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
D1001_YAML = (
    Path(__file__).resolve().parent.parent / "firmware" / "d1001" / "d1001.yaml"
)


async def test_the_installers_write_the_firmware_without_erasing_the_whole_chip(
    admin: httpx.AsyncClient, firmware_dir: Path
) -> None:
    """ESP Web Tools erases the whole chip on an install unless it takes the display for one running
    this firmware (`checkSameFirmware`); the chip erase would wipe the display's lxkeys partition,
    where it keeps each server's key, so a display moved back to a server would be claimed again.
    Only ESPHome reporting this firmware's own device name counts: any other display is erased."""
    build(firmware_dir, NEW, factory=FACTORY)
    page = (await admin.get("/admin/install")).text
    no_erase = page.find("/static/js/install-no-erase.js")
    installer = page.find("/static/js/vendor/esp-web-tools/install-button.js")
    assert 0 <= no_erase < installer  # set on every installer before one can be pressed
    pattern = OWN_FIRMWARE_NAMES[HardwareModel.D1001]
    assert page.count(f'data-own-firmware="{pattern}"') == 2  # Install and Connect
    script = (STATIC_JS / "install-no-erase.js").read_text()
    assert 'querySelectorAll("esp-web-install-button")' in script
    assert "button.dataset.ownFirmware" in script
    assert 'info.firmware === "ESPHome"' in script
    assert (
        "checkSameFirmware: (_manifest, info) => isOwnFirmware(pattern, info)" in script
    )
    # The pattern is this firmware's ESPHome name with ESPHome's MAC suffix, and nothing else.
    devicename = re.search(
        r"^\s*devicename:\s*(\S+)", D1001_YAML.read_text(), re.MULTILINE
    )
    assert devicename
    own = re.compile(pattern)
    assert own.search(f"{devicename.group(1)}-a1b2c3")
    for foreign in (
        "luxwx_d1001-a1b2c3",  # luxwx's firmware
        "esphome-web-a1b2c3",  # ESPHome Web's default build
        "luxtokens_d1001_host-a1b2c3",  # the simulator's build
        "luxtokens_d1001",  # no MAC suffix
        "luxtokens_d1001-a1b2c3-x",
        "x-luxtokens_d1001-a1b2c3",
    ):
        assert not own.search(foreign), foreign
    # The installer's own decision, as vendored: the same firmware installs without the erase,
    # and an override decides what is the same.
    (dialog,) = (STATIC_JS / "vendor" / "esp-web-tools").glob("install-dialog-*.js")
    vendored = dialog.read_text()
    assert "_isSameFirmware?this._startInstall(!1)" in vendored
    assert "overrides.checkSameFirmware(this._manifest,this._info)" in vendored
