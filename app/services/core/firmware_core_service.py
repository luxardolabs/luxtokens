"""The firmware the server offers its displays: the builds in FIRMWARE_DIR, read from disk.

Layout, one directory per build: <FIRMWARE_DIR>/<model>/<version>/firmware.ota.bin, with
firmware.factory.bin beside it when the build has one, and version.txt holding the build string
the display reports (its directory's name). The image ships the release's build; dev's folder
takes new builds (docs/HOSTING.md). The newest build of a model (by its version.txt's time) is
the one offered. A build whose files are missing, whose version.txt disagrees with its directory
or whose OTA file is not an ESP app image is not offered, and is logged.
"""

import hashlib
import logging
import re
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import settings
from app.core.esp_firmware import is_valid_app_image, is_valid_flash_image
from app.models.enum_model import HardwareModel
from app.schemas.firmware_schema import FirmwareRelease

logger = logging.getLogger(__name__)

OTA_FILE = "firmware.ota.bin"
FACTORY_FILE = "firmware.factory.bin"
VERSION_FILE = "version.txt"
# A build string as the firmware reports it (2026.12.3+df4a6f4): letters, digits, . _ + -.
VERSION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,49}")
# The builds an update over WiFi may replace. A build before 5a73c9f keeps no server address of
# its own (only the one built in), and an update leaves the partition table as it was, with no
# lxcfg block, so after the published build (no server built in) such a display would have no
# server: it needs a USB flash. A build is <year>.<month>.<micro>+<sha>, the date part from VERSION:
# every build dated UPDATE_FLOOR_DATE or later came after 5a73c9f; of the 2026.12.2 builds, those
# from 5a73c9f to c8102de^ (`git log --format=%h --abbrev=7 5a73c9f^..c8102de^`) qualify.
UPDATE_FLOOR_DATE = (2026, 12, 3)
UPDATE_LAST_DATE_BEFORE = (2026, 12, 2)
UPDATE_LAST_DATE_BUILDS = frozenset(
    {
        "4d26848",
        "5ca52c7",
        "520de55",
        "1a1bfb8",
        "2399060",
        "4ebd60c",
        "a478b26",
        "677a7f2",
        "d88913f",
        "57b1f99",
        "af767a9",
        "f804560",
        "e96433b",
        "dfad653",
        "34c19e7",
        "32a3a88",
        "5bfe86e",
        "4a57d4d",
        "64acb4b",
        "34389b2",
        "32be948",
        "0723ab9",
        "1b7be70",
        "c2e42aa",
        "c2d3206",
        "4ad5043",
        "4b74562",
        "7add148",
        "6b703f2",
        "123ab5a",
        "0370c85",
        "12ac559",
        "5a73c9f",
    }
)
# A build from a tree with uncommitted changes ends -dirty (firmware/d1001/Makefile, BUILD): it
# is that commit's build, dated as it is.
_BUILD = re.compile(r"(\d{4})\.(\d{1,2})\.(\d{1,4})(?:\+([0-9a-f]{7,40})(?:-dirty)?)?")
# Larger than any D1001 app partition: a bigger file is not one of its builds.
MAX_IMAGE_BYTES = 16 * 1024 * 1024
_CHUNK = 1024 * 1024

# (path, size, mtime_ns) -> md5: a file is hashed once until it changes.
_md5_cache: dict[tuple[str, int, int], str] = {}


# The OTA image last sent, by its file's key: every download shares these bytes, so clients that
# take their time (or never read) do not each hold a copy.
_ota_held: dict[tuple[str, int, int], bytes] = {}


def _md5(path: Path) -> str:
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _md5_cache:
        digest = hashlib.md5(usedforsecurity=False)
        with path.open("rb") as f:
            while chunk := f.read(_CHUNK):
                digest.update(chunk)
        _md5_cache[key] = digest.hexdigest()
    return _md5_cache[key]


def _head(path: Path, size: int) -> bytes:
    with path.open("rb") as f:
        return f.read(size)


def _is_regular_file(path: Path) -> bool:
    """A file in the folder itself: a symlink could point anywhere on the server."""
    return path.is_file() and not path.is_symlink()


def updatable(running: str | None) -> bool:
    """Whether a display running `running` may be updated over WiFi (UPDATE_FLOOR_DATE); an
    unknown or unparseable build may not."""
    match = _BUILD.fullmatch(running or "")
    if match is None:
        return False
    date = (int(match[1]), int(match[2]), int(match[3]))
    if date >= UPDATE_FLOOR_DATE:
        return True
    sha = match[4] or ""
    return date == UPDATE_LAST_DATE_BEFORE and sha[:7] in UPDATE_LAST_DATE_BUILDS


class FirmwareCoreService:
    """Reads the firmware folder. No database: the folder is the record."""

    def __init__(self, root: str | None = None) -> None:
        self.root = Path(root or settings.firmware_dir)

    def _build(self, model: HardwareModel, build_dir: Path) -> FirmwareRelease | None:
        """A build the server can offer, or None. A file the server cannot read (its mode, its
        owner) skips that build: a display's config never fails on the firmware folder."""
        try:
            return self._read_build(model, build_dir)
        except OSError as e:
            logger.warning(
                "firmware build skipped: unreadable (%s)",
                type(e).__name__,
                extra={"model": model.value, "version": build_dir.name},
            )
            return None

    def _read_build(
        self, model: HardwareModel, build_dir: Path
    ) -> FirmwareRelease | None:
        version = build_dir.name
        ota, factory, stamp = (
            build_dir / OTA_FILE,
            build_dir / FACTORY_FILE,
            build_dir / VERSION_FILE,
        )
        if build_dir.is_symlink() or not VERSION_PATTERN.fullmatch(version):
            logger.warning(
                "firmware build skipped: its directory is not a version",
                extra={"model": model.value},
            )
            return None
        if not (_is_regular_file(ota) and _is_regular_file(stamp)):
            logger.warning(
                "firmware build skipped: no %s or %s",
                OTA_FILE,
                VERSION_FILE,
                extra={"model": model.value, "version": version},
            )
            return None
        if _head(stamp, 64).decode("ascii", "replace").strip() != version:
            logger.warning(
                "firmware build skipped: version.txt names another version",
                extra={"model": model.value, "version": version},
            )
            return None
        ota_bytes = ota.stat().st_size
        if not 0 < ota_bytes <= MAX_IMAGE_BYTES or not is_valid_app_image(
            _head(ota, 1)
        ):
            logger.warning(
                "firmware build skipped: its OTA file is not an ESP app image",
                extra={"model": model.value, "version": version},
            )
            return None
        factory_bytes: int | None = None
        if _is_regular_file(factory):
            size = factory.stat().st_size
            if 0 < size <= MAX_IMAGE_BYTES * 2 and is_valid_flash_image(
                _head(factory, 0x2001)
            ):
                factory_bytes = size
        return FirmwareRelease(
            hardware_model=model,
            version=version,
            ota_md5=_md5(ota),
            ota_bytes=ota_bytes,
            factory_bytes=factory_bytes,
            built_at=datetime.fromtimestamp(stamp.stat().st_mtime, UTC),
        )

    def releases(self, model: HardwareModel) -> list[FirmwareRelease]:
        """Every usable build of `model`, the newest first."""
        model_dir = self.root / model.value
        try:
            if model_dir.is_symlink() or not model_dir.is_dir():
                return []
            build_dirs = [d for d in model_dir.iterdir() if d.is_dir()]
        except OSError as e:
            logger.warning(
                "firmware folder unreadable (%s): no build offered",
                type(e).__name__,
                extra={"model": model.value},
            )
            return []
        builds = [
            build
            for build_dir in build_dirs
            if (build := self._build(model, build_dir)) is not None
        ]
        return sorted(builds, key=lambda b: (b.built_at, b.version), reverse=True)

    def offered(self, model: HardwareModel) -> FirmwareRelease | None:
        """The build the server sends a display of `model` that runs another one."""
        builds = self.releases(model)
        return builds[0] if builds else None

    def installable(self, model: HardwareModel) -> FirmwareRelease | None:
        """The build the install page flashes over USB: the newest with a factory image, which the
        build offered over WiFi may not have."""
        return next(
            (b for b in self.releases(model) if b.factory_bytes is not None), None
        )

    def ota_image(self, model: HardwareModel, version: str) -> tuple[bytes, str] | None:
        """The OTA image and its MD5 for `version`, while it is the build offered; None
        otherwise (a display is only ever sent the offered build). Read whole once: an app
        image is a few megabytes, and it is kept while it is the one sent."""
        offer = self.offered(model)
        if offer is None or offer.version != version:
            return None
        path = self.root / model.value / version / OTA_FILE
        try:
            stat = path.stat()
            key = (str(path), stat.st_size, stat.st_mtime_ns)
            if (held := _ota_held.get(key)) is not None:
                return held, offer.ota_md5
            image = path.read_bytes()
        except OSError:
            return None  # gone or unreadable since the scan: no build to send
        if hashlib.md5(image, usedforsecurity=False).hexdigest() != offer.ota_md5:
            return (
                None  # replaced while being read: offered again at the next config read
            )
        _ota_held.clear()
        _ota_held[key] = image
        return image, offer.ota_md5

    def factory_image(self, model: HardwareModel, version: str) -> bytes | None:
        """The factory image of `version` (what the install page flashes at 0x0), while it is
        the build to install (installable); None otherwise. Read whole, like the OTA image."""
        offer = self.installable(model)
        if offer is None or offer.version != version:
            return None
        try:
            image = (self.root / model.value / version / FACTORY_FILE).read_bytes()
        except OSError:
            return None  # gone or unreadable since the scan
        if len(image) != offer.factory_bytes or not is_valid_flash_image(
            image[:0x2001]
        ):
            return None  # replaced while being read
        return image
