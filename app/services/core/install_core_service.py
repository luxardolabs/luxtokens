"""The browser installer's files (docs/ADMIN.md, "Installing a display"): what ESP Web Tools
flashes onto a display over USB.

The manifest names two parts: the offered build's factory image at 0x0, and a 4 KB config block
at 0xC20000 (the firmware's `lxcfg` partition, firmware/d1001/partitions-d1001.csv) naming this
server, so the display knows where to register with nothing typed. The block's layout is the
firmware's (firmware/d1001/components/luxwx_captive_portal/portal_input.h, lxcfg_server): bytes
0-7 `LXCFG1\\0\\0`; 8-9 the URL's length, little-endian, 1 to 200; the URL; the zlib CRC-32 of
the URL, little-endian; the rest 0xFF. The display takes it only when it holds no server yet, and
only an https URL.
"""

import struct
import zlib

from app.models.enum_model import HardwareModel
from app.schemas.install_schema import InstallBuild, InstallManifest, InstallPart
from app.services.core.firmware_core_service import FirmwareCoreService

LXCFG_MAGIC = b"LXCFG1\x00\x00"
LXCFG_OFFSET = 0xC20000
LXCFG_SIZE = 0x1000
# The firmware's own limit on a server address (portal_input.h, SERVER_URL_MAX), under the
# block's length field, and the characters it refuses in one.
SERVER_URL_MAX = 128
SERVER_URL_REFUSED = frozenset('"\\<>@?#')
# The chip ESP Web Tools must find on the port for each model's build.
CHIP_FAMILIES = {HardwareModel.D1001: "ESP32-P4"}
PRODUCT_NAMES = {HardwareModel.D1001: "luxtokens D1001 desk display"}
# The name a display running this server's firmware reports over Improv: the firmware's ESPHome
# name (firmware/d1001/d1001.yaml `devicename`) and its MAC suffix, "-" and the MAC's last three
# bytes in lowercase hex. Only such a display is written without a whole-chip erase
# (static/js/install-no-erase.js); any other, a foreign ESPHome build included, is erased whole.
OWN_FIRMWARE_NAMES = {HardwareModel.D1001: r"^luxtokens_d1001-[0-9a-f]{6}$"}


def server_url_usable(origin: str) -> bool:
    """Whether a display would take `origin` as its server from the config block: the
    firmware's valid_server_url (portal_input.h), which the block's reader applies. An https
    address of at most SERVER_URL_MAX printable ASCII characters with a host right after the
    scheme, nothing a JSON string or a header would escape, no `user@` and no query or
    fragment."""
    url = origin.rstrip("/")
    return (
        len(url) <= SERVER_URL_MAX
        and url.startswith("https://")
        and len(url) > len("https://")
        and url[len("https://")] not in "/:?#."
        and all(" " < c <= "~" and c not in SERVER_URL_REFUSED for c in url)
    )


def lxcfg_block(origin: str) -> bytes:
    """The config block naming `origin` (scheme and host, no trailing slash). ValueError for an
    address the display would not take (server_url_usable)."""
    if not server_url_usable(origin):
        raise ValueError("the install block names an address the display takes")
    url = origin.rstrip("/").encode()
    body = (
        LXCFG_MAGIC
        + struct.pack("<H", len(url))
        + url
        + struct.pack("<I", zlib.crc32(url))
    )
    return body + b"\xff" * (LXCFG_SIZE - len(body))


def offered_manifest(
    model: HardwareModel, version: str, factory_path: str, block_path: str
) -> InstallManifest | None:
    """The manifest for `version` of `model` while it is the offered build with a factory
    image; None otherwise (a manifest for an older build would flash what the server no longer
    serves)."""
    offer = FirmwareCoreService().offered(model)
    if offer is None or offer.version != version or offer.factory_bytes is None:
        return None
    return manifest(model, version, factory_path, block_path)


def manifest(
    model: HardwareModel, version: str, factory_path: str, block_path: str
) -> InstallManifest:
    """The ESP Web Tools manifest flashing `version` of `model`: the factory image at 0x0 and the
    config block at LXCFG_OFFSET. The display asks for WiFi over the USB port (Improv) once it
    boots."""
    return InstallManifest(
        name=PRODUCT_NAMES[model],
        version=version,
        # The factory image covers the flash from 0x0 past the stored settings (nvs, otadata):
        # writing it resets them without a whole-flash erase.
        new_install_prompt_erase=False,
        new_install_improv_wait_time=20,
        builds=[
            InstallBuild(
                chip_family=CHIP_FAMILIES[model],
                parts=[
                    InstallPart(path=factory_path, offset=0),
                    InstallPart(path=block_path, offset=LXCFG_OFFSET),
                ],
            )
        ],
    )
