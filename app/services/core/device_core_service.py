"""The desk display lifecycle (docs/API.md, "Device API"): register, authenticate, config,
telemetry, claim codes.

A key is `ltd_` and 43 URL-safe characters (32 random bytes). The row keeps its next 8 characters
(`api_key_prefix`, to find the row) and the SHA-256 of the whole key, compared in constant time:
the key has 256 bits of entropy, so a fast hash is as strong as a slow one here.

A claim code is 6 characters from an alphabet without the look-alikes (0/O, 1/I), valid 24 h, and
unique while set.
"""

import hashlib
import hmac
import json
import logging
import re
import secrets
import unicodedata
import uuid
from collections import Counter
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.route_urls import route_path
from app.crud import device_crud, playlist_crud
from app.models.device_model import (
    Device,
    DevicePlaylist,
    DeviceTelemetry,
    DeviceWaitingKey,
)
from app.models.enum_model import (
    DevicePage,
    DeviceStatus,
    HardwareModel,
    NightMode,
    ResetReason,
    ThemeScheme,
    TimeFormat,
    UpdateState,
)
from app.schemas.device_schema import (
    Brightness,
    ClaimCode,
    ClaimPreview,
    DeviceBoot,
    DeviceConfig,
    DeviceCrashes,
    DeviceDetail,
    DeviceIdentity,
    DevicePageFrames,
    DeviceReading,
    DeviceRegisterRequest,
    DeviceRegistration,
    DeviceSettings,
    DeviceSummary,
    DeviceTelemetryIn,
    PageFramesReading,
    PanelSettings,
    Playlist,
    PlaylistSettings,
    StoredCrash,
    Theme,
)
from app.schemas.device_waiting_schema import WaitingDisplay
from app.schemas.firmware_schema import DisplayFirmware, FirmwareRelease
from app.services.core.firmware_core_service import FirmwareCoreService, updatable

KEY_PREFIX = "ltd_"
KEY_BYTES = 32
KEY_LOOKUP_CHARS = 8
# Every key the server issues: `ltd_` and token_urlsafe(32)'s 43 characters. Anything else is
# refused before a query (a NUL, which PostgreSQL cannot compare, among them).
_KEY_SHAPE = re.compile(r"ltd_[A-Za-z0-9_-]{43}")
CLAIM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CLAIM_CODE_LENGTH = 6
CLAIM_CODE_TTL = timedelta(hours=24)
CLAIM_CODE_DRAWS = 10
CONFIG_SECONDS = 300
# An unclaimed device not heard from in this long is removed when the next registration comes in:
# registering needs only a MAC, so nothing else bounds the unclaimed rows. A display that comes
# back later answers 401 and registers again.
UNCLAIMED_KEPT_FOR = timedelta(days=7)
# A registration that lost a race on a unique column (the MAC, a claim code, a key prefix) is
# run again; the second attempt sees the winner's row.
REGISTER_ATTEMPTS = 3
PAGE_SECONDS_RANGE = (1, 3600)
# The display page's reports: the last hour's (a display reports every CONFIG_SECONDS), at
# most this many.
logger = logging.getLogger(__name__)

READINGS_SINCE = timedelta(hours=1)
READINGS_SHOWN = 12
# How far back a display's frame timings are read: a firmware version's run on the desk.
FRAMES_SINCE = timedelta(days=30)
# `make device-crashes`: the last crash and the starts of the last 30 days, at most 20 starts.
CRASHES_SINCE = timedelta(days=30)
MAX_BOOTS = 20
_RESET_REASONS = {r.value for r in ResetReason}
# A start is a report whose uptime (the display's as it builds the report) did not grow past the
# report before it's, or whose boot (its time less its uptime) lies more than BOOT_JITTER after
# the latest boot seen: a restart caught between two reports. The same boot read from two
# reports differs by the network's delay (a slow TLS handshake, retransmits) and the uptime's
# whole seconds.
BOOT_JITTER = timedelta(seconds=15)
# An uptime past this (100 years) is no real display's (a counter read wrong): it is no start.
MAX_UPTIME_SECONDS = 100 * 365 * 86400


def boot_starts(
    reports: list[tuple[datetime, int, str | None, str | None]], since: datetime
) -> list[DeviceBoot]:
    """The first report after each start among a display's reports (oldest first, from `since`
    on), newest first: one whose uptime is no more than the report before it's (two reports of
    one boot always grow), or whose boot lies more than BOOT_JITTER after the latest boot seen.
    The range's first report is a start only when its boot lies inside the range: a display up
    for longer than the range started before it."""
    starts: list[DeviceBoot] = []
    last_boot: datetime | None = None
    last_uptime: int | None = None
    for time, uptime, reason, firmware in reports:
        if not 0 <= uptime <= MAX_UPTIME_SECONDS:
            continue
        boot = time - timedelta(seconds=uptime)
        if last_boot is None or last_uptime is None:
            started = boot >= since
        else:
            started = uptime <= last_uptime or boot > last_boot + BOOT_JITTER
        if started or last_boot is None or boot > last_boot:
            last_boot = boot
        last_uptime = uptime
        if started:
            starts.append(
                DeviceBoot(
                    reported_at=time,
                    reset_reason=ResetReason(reason)
                    if reason in _RESET_REASONS
                    else None,
                    firmware_version=firmware,
                    uptime_seconds=uptime,
                )
            )
    return starts[::-1]


DEFAULT_PAGES = [
    DevicePage.OVERVIEW,
    DevicePage.SESSIONS,
    DevicePage.REQUESTS,
    DevicePage.BREAKDOWN,
    DevicePage.HOSTS,
    DevicePage.TODAY,
    DevicePage.TRENDS,
]


def offered_pages() -> list[DevicePage]:
    """Every screen this server can fill: all but the hosts screen when no InfluxDB is configured
    (`settings.influx`) or no host is named (`settings.metric_hosts`), which leaves it nothing to
    draw."""
    hosts = settings.influx is not None and bool(settings.metric_hosts)
    return [p for p in DevicePage if p is not DevicePage.HOSTS or hosts]


def standard_pages() -> list[DevicePage]:
    """The standard screens this server can fill, in order."""
    offered = offered_pages()
    return [p for p in DEFAULT_PAGES if p in offered]


# How long a screen stays before the next, where neither it nor its playlist says otherwise.
DEFAULT_ROTATE_SECONDS = 30
DEFAULT_PAGE_SECONDS = {
    DevicePage.OVERVIEW: 30,
    DevicePage.SESSIONS: 15,
    DevicePage.REQUESTS: 10,
    DevicePage.BREAKDOWN: 60,
    DevicePage.HOSTS: 60,
    DevicePage.TODAY: 60,
    DevicePage.TRENDS: 60,
    DevicePage.SPARK: 30,
    DevicePage.NOW: 15,
    DevicePage.MONTH: 60,
    DevicePage.INSIGHTS: 60,
    # The overview's: CLOCK shows its spend.
    DevicePage.CLOCK: 30,
}
DEFAULT_PACK = "ember"

MESSAGES = {
    DeviceStatus.UNCLAIMED: "Scan the code to add this display",
    DeviceStatus.DISABLED: "This display is turned off in luxtokens",
}

THEMES_CSS = Path(__file__).resolve().parents[2] / "static" / "css" / "themes.css"
_BLOCK = re.compile(
    r'\[data-theme="([a-z]+)"\]\[data-scheme="(dark|light)"\]\s*\{([^}]*)\}', re.S
)
_COLOR = re.compile(r"--([a-z0-9-]+):\s*(#[0-9a-f]{6})\s*;")


# Registering needs no credential, so what waits to be claimed is bounded: this many unclaimed
# displays (first_to_go says which is dropped past it; it answers 401 and registers again), and
# this many registrations of one MAC beside the newest, those still asking aside. An address
# registers at most 10 an hour. More than a whole IPv4 /24 holds at HOME_DISPLAYS an address
# (759): to fill the list it must hold more on some address than a home does, and those go first.
UNCLAIMED_KEPT = 1000
WAITING_KEPT = 64
# A waiting display asks every 10 to 15 s: one not heard from for this long has stopped.
STILL_ASKING = timedelta(minutes=2)
# The displays one home may be setting up at once: an address holding fewer than this counts as
# holding no more than one with a single display.
HOME_DISPLAYS = 3
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def first_to_go(waiting: list[WaitingDisplay], now: datetime) -> WaitingDisplay:
    """Which to drop when too many wait. The address holding the most (HOME_DISPLAYS or more; any
    fewer count alike) loses one of its own: one that has stopped asking, the longest silent first, else its latest, so a sender who keeps many
    asking never ends one that came before them. Of several addresses holding as many, the one
    whose latest came first loses it: a sender with an address for each of its displays ends its
    own older ones before a display just switched on."""
    per_address = {
        address: max(n, HOME_DISPLAYS)
        for address, n in Counter(w.address for w in waiting).items()
    }
    most = max(per_address.values())
    theirs = [w for w in waiting if per_address[w.address] == most]
    silent = [w for w in theirs if now - w.asked_at > STILL_ASKING]
    if silent:
        return min(silent, key=lambda w: w.asked_at)
    latest: dict[str | None, WaitingDisplay] = {}
    for w in sorted(theirs, key=lambda w: w.since):
        latest[w.address] = w
    return min(latest.values(), key=lambda w: w.since)


# A display's reports: the longest any page or command looks back.
REPORTS_KEPT_FOR = timedelta(days=30)
# A display reports once every CONFIG_SECONDS, and again after a restart or a changed setting: this
# many are stored in that time, so one key cannot fill the store.
REPORTS_PER_CYCLE = 10


class DeviceStateError(Exception):
    """The change does not apply to the device as it stands (turning on or off a display no
    admin has claimed)."""


class DeviceKeyError(Exception):
    """The bearer key names no device (deleted, replaced, or never issued)."""


@cache
def palettes() -> dict[tuple[str, ThemeScheme], dict[str, str]]:
    """Every pack and scheme's colors from the web page's stylesheet: CSS variable (no `--`) →
    `#rrggbb`. Non-color variables (the shadow) are left out."""
    found: dict[tuple[str, ThemeScheme], dict[str, str]] = {}
    for pack, scheme, body in _BLOCK.findall(THEMES_CSS.read_text()):
        found[(pack, ThemeScheme(scheme))] = dict(_COLOR.findall(body))
    return found


def theme_packs() -> list[str]:
    """The pack names, in the stylesheet's order."""
    return list(dict.fromkeys(pack for pack, _ in palettes()))


# A name the config answer carries back: short enough that the answer stays well inside the
# firmware's 8 KiB buffer, and a line of text.
NAME_MAX = 64


# Format characters a person's name may hold: the joiner and the variation selector inside
# emoji sequences (👩‍💻, 🏳️‍🌈). Other format characters (zero-width spaces, bidi overrides) are
# refused.
NAME_FORMAT_CHARS = frozenset({"\u200d", "\ufe0f"})
# Letters and symbols that Unicode draws as blank: the Hangul fillers, the empty braille cell and
# the null note head, and the blank hieroglyphs.
BLANK_CHARS = frozenset("\u115f\u1160\u3164\uffa0\u2800\U0001d159\U00013441\U00013442")


def _draws(char: str) -> bool:
    """Whether the character shows something by itself: a letter, number, punctuation or symbol
    that is not a blank one. A space, a joiner or a combining mark does not."""
    return unicodedata.category(char)[0] in "LNPS" and char not in BLANK_CHARS


def is_device_name(name: str) -> bool:
    """Whether a display or a playlist can carry the name: 1 to NAME_MAX characters, at least one
    of which draws something, and a line of text: printable, plain spaces, and the joiners of
    emoji sequences."""
    return (
        1 <= len(name) <= NAME_MAX
        and any(_draws(c) for c in name)
        and all(
            c == " " or c in NAME_FORMAT_CHARS or (c.isprintable() and not c.isspace())
            for c in name
        )
    )


def is_well_formed_key(api_key: str) -> bool:
    """Whether `api_key` has the shape of a key the server issues."""
    return _KEY_SHAPE.fullmatch(api_key) is not None


def lookup_prefix(api_key: str) -> str:
    """The key's characters after `ltd_` that find its row; the rest only the hash proves."""
    return api_key[len(KEY_PREFIX) : len(KEY_PREFIX) + KEY_LOOKUP_CHARS]


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def _new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(KEY_BYTES)


def normalize_claim_code(code: str) -> str:
    """A code as the admin typed it, in the form the device shows: no spaces, upper case."""
    return "".join(code.split()).upper()


def is_claim_code(code: str) -> bool:
    """Whether a typed code has the shape of one the server issues."""
    shown = normalize_claim_code(code)
    return len(shown) == CLAIM_CODE_LENGTH and set(shown) <= set(CLAIM_ALPHABET)


def _new_claim_code() -> str:
    return "".join(secrets.choice(CLAIM_ALPHABET) for _ in range(CLAIM_CODE_LENGTH))


def _now() -> datetime:
    return datetime.now(UTC)


# A device's every call counts as seen, its row written at most once in this long: a display
# reads usage every 10 to 60 s, and the admin shows when it was last heard from to the minute.
SEEN_EVERY = timedelta(minutes=1)


def _seen(device: Device, now: datetime) -> None:
    """Mark the device seen now, unless it was marked within SEEN_EVERY."""
    if device.last_seen_at is None or now - device.last_seen_at >= SEEN_EVERY:
        device.last_seen_at = now


# What is no setting: the clock and a waiting code's lifetime, which change with every call,
# and the update offer, which the config call reads from the firmware folder and a usage read
# never does (a build offered reaches the display at its next config_seconds).
_UNVERSIONED = {
    "server_time_utc",
    "claim_code_expires_at",
    "firmware_version",
    "firmware_url",
    "firmware_md5",
    "config_version",
}


# A config's update fields when no update is offered.
_NO_UPDATE: dict[str, str | None] = {
    "firmware_version": None,
    "firmware_url": None,
    "firmware_md5": None,
}


def config_version(config: DeviceConfig) -> str:
    """The version of a config's settings: the same settings give the same version, and any
    change to one the device reads (its playlist, theme, brightness, clock, name, status) gives
    another."""
    # Keys sorted: a mapping's order (page_seconds, the palette) is no change to a setting.
    settings_json = json.dumps(
        config.model_dump(mode="json", exclude=_UNVERSIONED), sort_keys=True
    )
    return hashlib.sha256(settings_json.encode()).hexdigest()[:16]


# A stored setting outside what the device API answers (a page id a later release dropped, a
# number an admin form or a hand UPDATE got wrong) is left out or clamped, never a 500 on every
# config call: the device could not read its settings again until the row was fixed.
_PAGE_IDS = frozenset(p.value for p in DevicePage)


def known_pages(stored: list[str]) -> list[DevicePage]:
    """The stored pages the API knows, in order, each once."""
    return [DevicePage(p) for p in dict.fromkeys(stored) if p in _PAGE_IDS]


def _pages(stored: list[str]) -> list[DevicePage]:
    """The stored pages the API knows and this server can fill, in order, each once; the
    standard screens when none is left."""
    offered = offered_pages()
    return [p for p in known_pages(stored) if p in offered] or standard_pages()


def _page_seconds(stored: object) -> dict[DevicePage, int]:
    """Each page's cadence: the stored whole number of seconds in range, else the default."""
    cadence = dict(DEFAULT_PAGE_SECONDS)
    if not isinstance(stored, Mapping):
        return cadence
    low, high = PAGE_SECONDS_RANGE
    for page, seconds in stored.items():
        if page in _PAGE_IDS and type(seconds) is int and low <= seconds <= high:
            cadence[DevicePage(page)] = seconds
    return cadence


def _page_show_seconds(stored: object) -> dict[DevicePage, int]:
    """The pages given their own show time: each stored whole number of seconds in range. A
    page not in it follows rotate_seconds."""
    if not isinstance(stored, Mapping):
        return {}
    low, high = PAGE_SECONDS_RANGE
    return {
        DevicePage(page): seconds
        for page, seconds in stored.items()
        if page in _PAGE_IDS and type(seconds) is int and low <= seconds <= high
    }


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


# What a display with no playlist shows: every standard screen, at its default cadence, each for
# DEFAULT_ROTATE_SECONDS.
STANDARD_SCREENS_NAME = "Standard screens"


def playlist_settings(playlist: DevicePlaylist | None) -> PlaylistSettings:
    """The screens `playlist` holds as a display reads them (a stored value out of range left
    out or clamped); the standard screens for none."""
    if playlist is None:
        return PlaylistSettings(
            name=STANDARD_SCREENS_NAME,
            pages=standard_pages(),
            page_seconds=dict(DEFAULT_PAGE_SECONDS),
            page_show_seconds={},
            rotate_seconds=DEFAULT_ROTATE_SECONDS,
        )
    return PlaylistSettings(
        name=playlist.name,
        pages=_pages(playlist.pages),
        page_seconds=_page_seconds(playlist.page_seconds),
        page_show_seconds=_page_show_seconds(playlist.page_show_seconds),
        rotate_seconds=_clamp(playlist.rotate_seconds, 0, 3600),
        show_countdown=playlist.show_countdown,
    )


PLAYLIST_GONE = "that playlist is not there any more"
# What an admin sets on a display (its edit page), by its column. The display's own gear panel
# writes the brightness and the theme too (PanelSettings).
SETTINGS_FIELDS = (
    "name",
    "playlist_id",
    "time_format",
    "brightness_day",
    "brightness_night",
    "night_start_hour",
    "night_end_hour",
    "night_mode",
    "clock_flip",
    "theme_pack",
    "theme_scheme",
    "auto_update",
)

DEFAULT_BRIGHTNESS = Brightness(day=80, night=20, night_start_hour=22, night_end_hour=7)


def _brightness(device: Device) -> Brightness:
    return Brightness(
        day=_clamp(device.brightness_day, 0, 100),
        night=_clamp(device.brightness_night, 0, 100),
        night_start_hour=_clamp(device.night_start_hour, 0, 23),
        night_end_hour=_clamp(device.night_end_hour, 0, 23),
    )


class DeviceCoreService:
    """The device lifecycle, in the request's transaction."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def register(
        self, body: DeviceRegisterRequest, address: str | None = None
    ) -> DeviceRegistration:
        """Register a device, or re-register one (same MAC), answering a new key and a claim
        code.

        A device nobody has claimed takes the new key as its own. A claimed device (active or
        disabled) keeps its key and goes on working: the new key is held as its pending key,
        which reads only the claim screen, and becomes the device's key when an admin claims the
        new code. Knowing a MAC is all a registration proves, so a stranger who sends one changes
        nothing an admin did not approve, and it ends nobody else's: a registration that was
        waiting keeps its key and its code beside the new one (WAITING_KEPT of them), so a
        display that was reset goes on showing a code that works. `address` is the caller's.

        Two registrations of one MAC at once (a device retrying a slow first boot) both
        succeed: the one whose insert loses on the MAC's unique index runs again, inside its
        own savepoint, as a re-registration of the row the other one made."""
        for _ in range(REGISTER_ATTEMPTS - 1):
            try:
                async with self.db.begin_nested():
                    return await self._register_once(body, address)
            except IntegrityError:
                continue
        async with self.db.begin_nested():
            return await self._register_once(body, address)

    async def _keep_waiting(self, device: Device) -> None:
        """Move the registration the device's row holds, still waiting, beside it. Past
        WAITING_KEPT, those that have stopped asking go, the longest silent first; one that still
        asks is never ended, whoever sent it: from outside, a display and a stranger look alike."""
        unclaimed = device.status is DeviceStatus.UNCLAIMED
        prefix = device.api_key_prefix if unclaimed else device.pending_key_prefix
        digest = device.api_key_hash if unclaimed else device.pending_key_hash
        if device.claim_code is None or prefix is None or digest is None:
            return
        now = _now()
        held = await device_crud.waiting_keys(self.db, device.id)
        await device_crud.add(
            self.db,
            DeviceWaitingKey(
                id=uuid.uuid4(),
                device_id=device.id,
                key_prefix=prefix,
                key_hash=digest,
                claim_code=device.claim_code,
                claim_code_expires_at=device.claim_code_expires_at,
                claim_address=device.claim_address,
                waiting_since=now,
            ),
        )
        # A code's lifetime starts again each time its display asks.
        still_asking = now + CLAIM_CODE_TTL - STILL_ASKING
        silent = sorted(
            (w.claim_code_expires_at or _EPOCH, w.id)
            for w in held
            if (w.claim_code_expires_at or _EPOCH) < still_asking
        )
        for _, waiting_id in silent[: max(len(held) + 1 - WAITING_KEPT, 0)]:
            await device_crud.delete_waiting_key(self.db, waiting_id)

    async def _keep_unclaimed(self, keep: int) -> None:
        """Drop unclaimed displays down to `keep`, one at a time (first_to_go)."""
        waiting = [
            WaitingDisplay(device_id, address, seen or _EPOCH, since)
            for device_id, address, seen, since in await device_crud.unclaimed(self.db)
        ]
        now = _now()
        while len(waiting) > keep:
            dropped = first_to_go(waiting, now)
            await device_crud.delete_unclaimed(self.db, dropped.id)
            waiting.remove(dropped)

    async def _register_once(
        self, body: DeviceRegisterRequest, address: str | None
    ) -> DeviceRegistration:
        # One at a time: each may delete other displays' rows before it locks its own.
        await device_crud.take_registration_turn(self.db)
        await device_crud.delete_unclaimed_unseen_since(
            self.db, _now() - UNCLAIMED_KEPT_FOR
        )
        await self._keep_unclaimed(UNCLAIMED_KEPT - 1)
        api_key = _new_key()
        prefix, digest = lookup_prefix(api_key), hash_key(api_key)
        # Locked: a claim committing meanwhile is seen, so the key never lands on a device
        # an admin has just claimed (it is held as pending instead).
        device = await device_crud.get_by_mac_for_update(self.db, body.mac_address)
        if device is None:
            device = Device(
                id=uuid.uuid4(),
                mac_address=body.mac_address,
                hardware_model=body.hardware_model,
                status=DeviceStatus.UNCLAIMED,
                brightness_day=DEFAULT_BRIGHTNESS.day,
                brightness_night=DEFAULT_BRIGHTNESS.night,
                night_start_hour=DEFAULT_BRIGHTNESS.night_start_hour,
                night_end_hour=DEFAULT_BRIGHTNESS.night_end_hour,
                theme_pack=DEFAULT_PACK,
                theme_scheme=ThemeScheme.DARK,
                time_format=TimeFormat.TWELVE,
                night_mode=NightMode.DIM,
                clock_flip=False,
                auto_update=True,
            )
        else:
            await self._keep_waiting(device)
        device.claim_address = address
        if device.status is DeviceStatus.UNCLAIMED:
            device.hardware_model = body.hardware_model
            device.firmware_version = body.firmware_version
            device.api_key_prefix, device.api_key_hash = prefix, digest
            device.pending_key_prefix = device.pending_key_hash = None
            device.last_seen_at = _now()
        else:
            device.pending_key_prefix, device.pending_key_hash = prefix, digest
        code = await self._issue_claim_code(device)
        await device_crud.add(self.db, device)
        return DeviceRegistration(
            device_id=device.id,
            api_key=api_key,
            claim_code=code.claim_code,
            claim_code_expires_at=code.claim_code_expires_at,
        )

    async def list_devices(self) -> list[DeviceSummary]:
        """Every device, for the admin's list."""
        return [
            DeviceSummary(
                id=d.id,
                name=d.name,
                mac_address=d.mac_address,
                status=d.status,
                firmware_version=d.firmware_version,
                wifi_rssi=d.wifi_rssi,
                last_seen_at=d.last_seen_at,
                claimed_at=d.claimed_at,
                playlist_name=d.playlist.name if d.playlist else None,
            )
            for d in await device_crud.list_all(self.db)
        ]

    async def authenticate(self, api_key: str) -> DeviceIdentity:
        """The device this key belongs to, and whether it is the device's pending key, or
        DeviceKeyError. A device's own key counts as the device seen (_seen)."""
        device, pending, waiting_id = await self._keyed(api_key)
        return DeviceIdentity(
            id=device.id,
            status=device.status,
            pending=pending,
            waiting_key_id=waiting_id,
        )

    async def authenticate_reader(self, api_key: str) -> DeviceIdentity:
        """As authenticate, for the usage reads: with the version of the settings the device's
        config call would answer now, which every usage answer carries."""
        device, pending, waiting_id = await self._keyed(api_key)
        identity = DeviceIdentity(
            id=device.id,
            status=device.status,
            pending=pending,
            waiting_key_id=waiting_id,
        )
        version = self._config_view(
            device, identity, device, None, "", _now(), offer=False
        ).config_version
        return identity.model_copy(update={"config_version": version})

    async def _keyed(self, api_key: str) -> tuple[Device, bool, uuid.UUID | None]:
        """The device the key belongs to, locked, whether the key is a pending one, and which
        waiting key it is when a newer registration came after it. The device's own key marks it
        seen; a pending key is not yet the device's.

        A claim moves a waiting key onto its device's row, so one that commits during the lookup
        can leave the key in neither place it looked: a key not found is looked up once more."""
        if not is_well_formed_key(api_key):
            raise DeviceKeyError
        try:
            return await self._find_key(api_key)
        except DeviceKeyError:
            return await self._find_key(api_key)

    async def _find_key(self, api_key: str) -> tuple[Device, bool, uuid.UUID | None]:
        """One lookup of the key (_keyed): on the devices' rows, then among the waiting keys."""
        digest = hash_key(api_key)
        # Locked for the rest of the request: whether this is the device's key or its pending
        # one cannot change under it (a claim committing meanwhile is waited for, then seen).
        for device in await device_crud.get_by_any_key_prefix_for_update(
            self.db, lookup_prefix(api_key)
        ):
            if hmac.compare_digest(device.api_key_hash, digest):
                _seen(device, _now())
                return device, False, None
            if device.pending_key_hash is not None and hmac.compare_digest(
                device.pending_key_hash, digest
            ):
                return device, True, None
        waiting = await device_crud.waiting_key_by_prefix(
            self.db, lookup_prefix(api_key)
        )
        if waiting is not None and hmac.compare_digest(waiting.key_hash, digest):
            device_row = await self._row(waiting.device_id)
            # Read again under the lock: a claim or a new key may have ended it meanwhile.
            await self._waiting(waiting.device_id, waiting.id)
            return device_row, True, waiting.id
        raise DeviceKeyError

    async def _waiting(
        self, device_id: uuid.UUID, waiting_id: uuid.UUID
    ) -> DeviceWaitingKey:
        """The waiting key, with its device's row locked; DeviceKeyError when it is gone."""
        for waiting in await device_crud.waiting_keys(self.db, device_id):
            if waiting.id == waiting_id:
                return waiting
        raise DeviceKeyError

    async def _claimable(
        self, device: Device, caller: DeviceIdentity
    ) -> Device | DeviceWaitingKey:
        """What holds the caller's claim code: the device's row, or its waiting key."""
        if caller.waiting_key_id is None:
            return device
        return await self._waiting(device.id, caller.waiting_key_id)

    async def _row(self, device_id: uuid.UUID) -> Device:
        """The caller's device, locked: every caller writes to it on what its status says."""
        device = await device_crud.get_for_update(self.db, device_id)
        if device is None:
            raise DeviceKeyError
        return device

    async def config(
        self, caller: DeviceIdentity, firmware_version: str | None, origin: str
    ) -> DeviceConfig:
        """The device's settings now; records that it was seen and what it runs. A pending
        key reads the claim screen only: unclaimed, its code, and none of the device's own
        settings or readings change. `origin` is the address the device called (scheme and
        host, no trailing slash): an update's link is on it, the one server the device takes
        firmware from."""
        device = await self._row(caller.id)
        now = _now()
        waiting = caller.pending or device.status is DeviceStatus.UNCLAIMED
        shown = await self._claimable(device, caller)
        if not caller.pending or device.status is DeviceStatus.UNCLAIMED:
            device.last_seen_at = now
        if not caller.pending and firmware_version:
            device.firmware_version = firmware_version[:50]
        if waiting:
            # The code on its screen stays the one to claim while it keeps asking: a display
            # left waiting past the code's lifetime still shows a code that works.
            if shown.claim_code is None:
                await self._issue_claim_code(shown)
            else:
                shown.claim_code_expires_at = now + CLAIM_CODE_TTL
        return self._config_view(device, caller, shown, firmware_version, origin, now)

    def _config_view(
        self,
        device: Device,
        caller: DeviceIdentity,
        shown: Device | DeviceWaitingKey,
        reported: str | None,
        origin: str,
        now: datetime,
        *,
        offer: bool = True,
    ) -> DeviceConfig:
        """What the config call answers the device now, with its settings' version; writes
        nothing. `shown` holds the claim code its screen shows while it waits. Without `offer`, the update fields are left empty and the firmware folder is
        not read (they are no part of the version)."""
        waiting = caller.pending or device.status is DeviceStatus.UNCLAIMED
        status = DeviceStatus.UNCLAIMED if waiting else device.status
        zone = ZoneInfo(settings.default_timezone)
        offset = now.astimezone(zone).utcoffset() or timedelta(0)
        # A pending key draws the claim screen in the default theme: it has not been shown the
        # device's settings. A pack the stylesheet no longer has falls back to the default.
        scheme = ThemeScheme.DARK if caller.pending else device.theme_scheme
        pack = DEFAULT_PACK if caller.pending else device.theme_pack
        if (pack, scheme) not in palettes():
            pack = DEFAULT_PACK
        palette = palettes()[(pack, scheme)]
        screens = playlist_settings(None if caller.pending else device.playlist)
        config = DeviceConfig(
            device_id=device.id,
            status=status,
            name=None if caller.pending else device.name,
            message=MESSAGES.get(status),
            claim_code=shown.claim_code if waiting else None,
            claim_code_expires_at=shown.claim_code_expires_at if waiting else None,
            # A pending key reads the standard screens: it has not been shown the device's
            # playlist.
            pages=screens.pages,
            page_seconds=screens.page_seconds,
            # Only the pages shown: an off page's show time is kept for the playlist's page.
            page_show_seconds={
                page: seconds
                for page, seconds in screens.page_show_seconds.items()
                if page in screens.pages
            },
            brightness=DEFAULT_BRIGHTNESS if caller.pending else _brightness(device),
            theme=Theme(pack=pack, scheme=scheme),
            palette=palette,
            theme_packs=theme_packs(),
            timezone=settings.default_timezone,
            timezone_offset_minutes=int(offset.total_seconds() // 60),
            server_time_utc=now,
            config_seconds=CONFIG_SECONDS,
            time_format=TimeFormat.TWELVE if caller.pending else device.time_format,
            night_mode=NightMode.DIM if caller.pending else device.night_mode,
            clock_flip=False if caller.pending else device.clock_flip,
            rotate_seconds=screens.rotate_seconds,
            show_countdown=screens.show_countdown,
            **(self._update(device, caller, reported, origin) if offer else _NO_UPDATE),
            config_version="",
        )
        return config.model_copy(update={"config_version": config_version(config)})

    @staticmethod
    def _update(
        device: Device,
        caller: DeviceIdentity,
        reported: str | None,
        origin: str,
    ) -> dict[str, str | None]:
        """The config's three firmware fields: set when an active device with auto-update on
        runs another build than the one offered for its model, one new enough to be updated over
        WiFi (firmware_core_service.updatable), else all None."""
        none = dict(_NO_UPDATE)
        if (
            caller.pending
            or device.status is not DeviceStatus.ACTIVE
            or not device.auto_update
        ):
            return none
        offer = FirmwareCoreService().offered(device.hardware_model)
        running = reported or device.firmware_version
        if offer is None or offer.version == running or not updatable(running):
            return none
        path = route_path(
            "api.devices.firmware", device_id=str(device.id), version=offer.version
        )
        return {
            "firmware_version": offer.version,
            "firmware_url": f"{origin}{path}",
            "firmware_md5": offer.ota_md5,
        }

    async def firmware_image(
        self, caller: DeviceIdentity, version: str
    ) -> tuple[bytes, str] | None:
        """The OTA image `version` names and its MD5, for an active device whose model it is
        the offered build of; None otherwise."""
        device = await device_crud.get(self.db, caller.id)
        if device is None or caller.pending or device.status is not DeviceStatus.ACTIVE:
            return None
        return FirmwareCoreService().ota_image(device.hardware_model, version)

    async def telemetry(
        self, caller: DeviceIdentity, report: DeviceTelemetryIn
    ) -> bool:
        """Store a report and keep its latest readings on the device; True when the report
        carried a crash, now stored. A pending key's report is answered and not stored: until an
        admin claims it, it is not the device's, and the display keeps its crash. Past
        REPORTS_PER_CYCLE in the last CONFIG_SECONDS a report's readings are kept on the device and
        the report itself is not stored: False, so its crash is sent again later. The device's row
        stays locked from here to the insert, so two reports at once are counted one after the
        other."""
        device = await device_crud.get_for_update(self.db, caller.id)
        if device is None:
            raise DeviceKeyError
        now = _now()
        if caller.pending or device.status is DeviceStatus.UNCLAIMED:
            # Not claimed: answered and not stored. A registration needs only a MAC, so what
            # an unclaimed key sends is no admin's device's yet.
            return False
        self._keep_readings(device, report, now)
        lately = await device_crud.telemetry_count_since(
            self.db, device.id, now - timedelta(seconds=CONFIG_SECONDS)
        )
        if lately >= REPORTS_PER_CYCLE:
            return False
        await device_crud.delete_telemetry_before(
            self.db, device.id, now - REPORTS_KEPT_FOR
        )
        await device_crud.add_telemetry(
            self.db,
            DeviceTelemetry(
                device_id=device.id,
                time=now,
                firmware_version=report.firmware_version,
                wifi_rssi=report.wifi_rssi,
                battery_voltage=report.battery_voltage,
                on_ac=report.on_ac,
                is_charging=report.is_charging,
                vsys_pg=report.vsys_pg,
                free_heap_bytes=report.free_heap_bytes,
                min_heap_bytes=report.min_heap_bytes,
                uptime_seconds=report.uptime_seconds,
                wake_reason=report.wake_reason,
                firmware_updated=report.firmware_updated,
                current_page=report.current_page,
                errors=[e.model_dump(mode="json") for e in report.errors],
                page_frames=(
                    None
                    if report.page_frames is None
                    else [f.model_dump(mode="json") for f in report.page_frames]
                ),
                reset_reason=report.reset_reason,
                crash=None
                if report.crash is None
                else report.crash.model_dump(mode="json"),
            ),
        )
        return report.crash is not None

    @staticmethod
    def _keep_readings(
        device: Device, report: DeviceTelemetryIn, now: datetime
    ) -> None:
        """A report's latest readings on the device's row, and that it was heard from."""
        device.last_seen_at = now
        if report.current_page is not None:
            device.current_page = report.current_page.value
            device.current_page_at = now
        if report.firmware_version:
            device.firmware_version = report.firmware_version
        # A reading the report left out (or that was garbage) keeps the last one known.
        if report.wifi_rssi is not None:
            device.wifi_rssi = report.wifi_rssi
        if report.battery_voltage is not None:
            device.battery_voltage = report.battery_voltage
        if report.on_ac is not None:
            device.on_ac = report.on_ac
        if report.is_charging is not None:
            device.is_charging = report.is_charging
        if report.vsys_pg is not None:
            device.vsys_pg = report.vsys_pg
        if report.uptime_seconds is not None:
            device.uptime_seconds = report.uptime_seconds

    async def refresh_claim_code(self, caller: DeviceIdentity) -> ClaimCode | None:
        """A fresh code for a device waiting to be claimed (unclaimed, or a pending key); None
        when the caller's key is a claimed device's own."""
        device = await self._row(caller.id)
        if not caller.pending and device.status is not DeviceStatus.UNCLAIMED:
            return None
        if not caller.pending:
            device.last_seen_at = _now()
        return await self._issue_claim_code(await self._claimable(device, caller))

    async def firmware_states(self) -> list[DisplayFirmware]:
        """Every display, with where it stands against the build offered for its model."""
        firmware = FirmwareCoreService()
        offered: dict[HardwareModel, FirmwareRelease | None] = {}
        states: list[DisplayFirmware] = []
        for device in await device_crud.list_all(self.db):
            if device.hardware_model not in offered:
                offered[device.hardware_model] = firmware.offered(device.hardware_model)
            offer = offered[device.hardware_model]
            if device.status is not DeviceStatus.ACTIVE:
                state = UpdateState.NOT_ACTIVE
            elif offer is None:
                state = UpdateState.NO_FIRMWARE
            elif offer.version == device.firmware_version:
                state = UpdateState.CURRENT
            elif not updatable(device.firmware_version):
                state = UpdateState.NEEDS_USB_FLASH
            elif not device.auto_update:
                state = UpdateState.AUTO_UPDATE_OFF
            else:
                state = UpdateState.OFFERED
            states.append(
                DisplayFirmware(
                    id=device.id,
                    name=device.name,
                    mac_address=device.mac_address,
                    status=device.status,
                    firmware_version=device.firmware_version,
                    state=state,
                )
            )
        return states

    def _settings(self, device: Device) -> DeviceSettings:
        """The device's settings as its config answer carries them (a stored value out of range
        is shown as the device reads it)."""
        pack = device.theme_pack if device.theme_pack in theme_packs() else DEFAULT_PACK
        return DeviceSettings(
            name=device.name,
            playlist_id=device.playlist_id,
            brightness=_brightness(device),
            theme=Theme(pack=pack, scheme=device.theme_scheme),
            auto_update=device.auto_update,
            time_format=device.time_format,
            night_mode=device.night_mode,
            clock_flip=device.clock_flip,
        )

    async def page_frames(
        self, device_id: uuid.UUID | None, firmware_version: str | None
    ) -> list[DevicePageFrames]:
        """Each display's (or the one `device_id` names) latest timings per screen over the last
        FRAMES_SINCE, from its reports of `firmware_version`, or of the build it runs now."""
        if device_id is None:
            devices = await device_crud.list_all(self.db)
        else:
            device = await device_crud.get(self.db, device_id)
            devices = [] if device is None else [device]
        since = _now() - FRAMES_SINCE
        found: list[DevicePageFrames] = []
        for device in devices:
            version = firmware_version or device.firmware_version
            rows = (
                []
                if version is None
                else await device_crud.latest_page_frames(
                    self.db, device.id, version, since
                )
            )
            screens: list[PageFramesReading] = []
            for entry, at in rows:
                try:
                    screens.append(
                        PageFramesReading.model_validate({**entry, "reported_at": at})
                    )
                except ValidationError as e:
                    logger.warning(
                        "page_frames entry skipped: not well formed (%d errors)",
                        e.error_count(),
                        extra={"device_id": str(device.id), "reported_at": at},
                    )
            found.append(
                DevicePageFrames(
                    id=device.id,
                    name=device.name,
                    firmware_version=version,
                    screens=screens,
                )
            )
        return found

    async def crashes(self, device_id: uuid.UUID | None) -> list[DeviceCrashes]:
        """Each display's (or the one `device_id` names) last crash and its last MAX_BOOTS
        starts, over the last CRASHES_SINCE, newest first."""
        if device_id is None:
            devices = await device_crud.list_all(self.db)
        else:
            device = await device_crud.get(self.db, device_id)
            devices = [] if device is None else [device]
        since = _now() - CRASHES_SINCE
        found: list[DeviceCrashes] = []
        for device in devices:
            crash = await device_crud.latest_crash(self.db, device.id, since)
            found.append(
                DeviceCrashes(
                    id=device.id,
                    name=device.name,
                    last_crash=(
                        None
                        if crash is None
                        else StoredCrash(
                            reported_at=crash[0].time,
                            firmware_version=crash[0].firmware_version,
                            lines=crash[1],
                        )
                    ),
                    boots=boot_starts(
                        await device_crud.uptimes(self.db, device.id, since), since
                    )[:MAX_BOOTS],
                )
            )
        return found

    async def detail(self, device_id: uuid.UUID) -> DeviceDetail | None:
        """A display for its settings page: settings, latest readings and the last hour's
        reports; None when no device has this id."""
        device = await device_crud.get(self.db, device_id)
        if device is None:
            return None
        reports = await device_crud.recent_telemetry(
            self.db, device.id, _now() - READINGS_SINCE, READINGS_SHOWN
        )
        return DeviceDetail(
            id=device.id,
            mac_address=device.mac_address,
            hardware_model=device.hardware_model,
            status=device.status,
            claimed_at=device.claimed_at,
            firmware_version=device.firmware_version,
            wifi_rssi=device.wifi_rssi,
            battery_voltage=device.battery_voltage,
            on_ac=device.on_ac,
            is_charging=device.is_charging,
            uptime_seconds=device.uptime_seconds,
            last_seen_at=device.last_seen_at,
            # A display that is waiting renews its code with every call: an expired one means
            # nobody is asking.
            pending_claim=any(
                until is not None and until > _now()
                for until in (
                    device.claim_code_expires_at if device.pending_key_hash else None,
                    *(
                        w.claim_code_expires_at
                        for w in await device_crud.waiting_keys(self.db, device.id)
                    ),
                )
            ),
            current_page=(
                DevicePage(device.current_page)
                if device.current_page in _PAGE_IDS
                else None
            ),
            current_page_at=device.current_page_at,
            settings=self._settings(device),
            playlist=(
                Playlist(
                    id=device.playlist.id, settings=playlist_settings(device.playlist)
                )
                if device.playlist
                else None
            ),
            screens=playlist_settings(device.playlist),
            readings=[
                DeviceReading.model_validate(r, from_attributes=True) for r in reports
            ],
        )

    async def update_settings(
        self,
        device_id: uuid.UUID,
        wanted: DeviceSettings,
        unchanged: Collection[str] = (),
    ) -> bool:
        """Store an admin's settings; the display reads them at its next config call. `unchanged`
        names the SETTINGS_FIELDS the admin left as the page showed them: each keeps its stored
        value, which another save or the display's gear panel may have set since. False when no
        device has this id; ValueError for a changed name the config answer could not carry, a
        theme pack the stylesheet does not have, or a playlist that is not there."""
        changed = {
            field: value
            for field, value in {
                "name": wanted.name,
                "playlist_id": wanted.playlist_id,
                "time_format": wanted.time_format,
                "brightness_day": wanted.brightness.day,
                "brightness_night": wanted.brightness.night,
                "night_start_hour": wanted.brightness.night_start_hour,
                "night_end_hour": wanted.brightness.night_end_hour,
                "night_mode": wanted.night_mode,
                "clock_flip": wanted.clock_flip,
                "theme_pack": wanted.theme.pack,
                "theme_scheme": wanted.theme.scheme,
                "auto_update": wanted.auto_update,
            }.items()
            if field not in unchanged
        }
        if (
            "name" in changed
            and wanted.name is not None
            and not is_device_name(wanted.name)
        ):
            raise ValueError(
                f"a device name is 1 to {NAME_MAX} characters of text, one of them visible"
            )
        if "theme_pack" in changed and wanted.theme.pack not in theme_packs():
            raise ValueError(f"no theme pack is named {wanted.theme.pack!r}")
        if (
            "playlist_id" in changed
            and wanted.playlist_id is not None
            and await playlist_crud.get_for_share(self.db, wanted.playlist_id) is None
        ):
            raise ValueError(PLAYLIST_GONE)
        device = await device_crud.get_for_update(self.db, device_id)
        if device is None:
            return False
        for field, value in changed.items():
            setattr(device, field, value)
        await device_crud.add(self.db, device)
        return True

    async def save_panel(
        self, caller: DeviceIdentity, wanted: PanelSettings, origin: str
    ) -> DeviceConfig:
        """Store what the display's gear panel changed (its brightness, its theme), and answer
        the config it now reads, its version moved with it. DeviceStateError unless the caller
        is an active display holding its own key; ValueError for a theme pack the stylesheet
        does not have."""
        pack = wanted.theme.pack if wanted.theme is not None else None
        if pack is not None and pack not in theme_packs():
            raise ValueError(f"no theme pack is named {pack!r}")
        device = await self._row(caller.id)
        if caller.pending or device.status is not DeviceStatus.ACTIVE:
            raise DeviceStateError
        if wanted.brightness is not None:
            if wanted.brightness.day is not None:
                device.brightness_day = wanted.brightness.day
            if wanted.brightness.night is not None:
                device.brightness_night = wanted.brightness.night
        if wanted.theme is not None:
            if wanted.theme.pack is not None:
                device.theme_pack = wanted.theme.pack
            if wanted.theme.scheme is not None:
                device.theme_scheme = wanted.theme.scheme
        await device_crud.add(self.db, device)
        return self._config_view(device, caller, device, None, origin, _now())

    async def set_enabled(self, device_id: uuid.UUID, enabled: bool) -> bool:
        """Turn a claimed display on (active: it shows usage) or off (disabled: it shows its
        message and reads nothing). False when no device has this id; DeviceStateError for a
        display no admin has claimed."""
        device = await device_crud.get_for_update(self.db, device_id)
        if device is None:
            return False
        if device.status is DeviceStatus.UNCLAIMED:
            raise DeviceStateError("claim the display before turning it on or off")
        device.status = DeviceStatus.ACTIVE if enabled else DeviceStatus.DISABLED
        await device_crud.add(self.db, device)
        return True

    async def replace_key(self, device_id: uuid.UUID) -> bool:
        """Swap the display's key for one nobody holds: the key it has (and a pending one)
        answers 401 from now on, so the display registers again and shows a claim code. A
        claimed display keeps its settings, and the key it registers with becomes its own when
        an admin claims that code. False when no device has this id."""
        device = await device_crud.get_for_update(self.db, device_id)
        if device is None:
            return False
        discarded = _new_key()
        device.api_key_prefix = lookup_prefix(discarded)
        device.api_key_hash = hash_key(discarded)
        device.pending_key_prefix = device.pending_key_hash = None
        # The code on its screen stood for a key that is gone: the next registration shows another.
        device.claim_code = device.claim_code_expires_at = None
        await device_crud.delete_waiting_keys(self.db, device.id)
        # The screen it reported was the old key's: the page marks none until it reports again.
        device.current_page = device.current_page_at = None
        await device_crud.add(self.db, device)
        return True

    async def delete(self, device_id: uuid.UUID) -> bool:
        """Remove the display and its reports. Its key answers 401, so it registers again as a
        new, unclaimed display. False when no device has this id."""
        device = await device_crud.get_for_update(self.db, device_id)
        if device is None:
            return False
        await device_crud.delete_device(self.db, device.id)
        return True

    async def claim_preview(self, claim_code: str) -> ClaimPreview | None:
        """The display holding `claim_code` while the code is live, as the claim page shows it
        before the claim; None when no display holds it or it has expired."""
        if not is_claim_code(claim_code):
            return None
        code, now = normalize_claim_code(claim_code), _now()
        shown: Device | DeviceWaitingKey | None
        shown = device = await device_crud.get_live_by_claim_code(self.db, code, now)
        if device is None:
            shown = waiting = await device_crud.live_waiting_key_by_code(
                self.db, code, now
            )
            if waiting is not None:
                device = await device_crud.get(self.db, waiting.device_id)
        if device is None or shown is None:
            return None
        return ClaimPreview(
            mac_address=device.mac_address,
            hardware_model=device.hardware_model,
            firmware_version=device.firmware_version,
            name=device.name,
            registered_again=device.status is not DeviceStatus.UNCLAIMED,
            code_asked_at=(
                shown.claim_code_expires_at - CLAIM_CODE_TTL
                if shown.claim_code_expires_at is not None
                else None
            ),
        )

    async def claim(
        self, claim_code: str, name: str | None, *, clear_name: bool = False
    ) -> DeviceIdentity | None:
        """An admin claims the device showing `claim_code`: it turns active, a pending key
        becomes its key (the one it had stops working), and the code is spent. None when no
        device holds the code or it has expired; ValueError for a name the config answer could
        not carry (see is_device_name). With no `name`
        the device keeps the one it has, or has none with `clear_name`.

        Another registration of the MAC moves the code from the device's row to a waiting key, so
        one that commits during the lookup can leave the code in neither place it looked: a code
        not found is looked up once more."""
        if name is not None and not is_device_name(name):
            raise ValueError(
                f"a device name is 1 to {NAME_MAX} characters of text, one of them visible"
            )
        if not is_claim_code(claim_code):
            return None
        now, code = _now(), normalize_claim_code(claim_code)
        device = await device_crud.get_live_by_claim_code_for_update(
            self.db, code, now
        ) or await device_crud.get_live_by_claim_code_for_update(self.db, code, now)
        if device is None:
            return None
        if device.claim_code != code:
            # The code of a registration beside the newest, read under the device's lock: another
            # claim or a new key may have ended it meanwhile.
            waiting = await device_crud.live_waiting_key_by_code(self.db, code, now)
            if waiting is None or waiting.device_id != device.id:
                return None
            device.api_key_prefix = waiting.key_prefix
            device.api_key_hash = waiting.key_hash
            device.current_page = device.current_page_at = None
        elif (
            device.status is not DeviceStatus.UNCLAIMED
            and device.pending_key_prefix is not None
            and device.pending_key_hash is not None
        ):
            device.api_key_prefix = device.pending_key_prefix
            device.api_key_hash = device.pending_key_hash
            # A new key: the screen the old one reported is not this one's.
            device.current_page = device.current_page_at = None
        device.pending_key_prefix = device.pending_key_hash = None
        device.status = DeviceStatus.ACTIVE
        device.claimed_at = now
        device.claim_code = device.claim_code_expires_at = None
        device.claim_address = None
        # The display is claimed: whoever else was waiting for its MAC registers again.
        await device_crud.delete_waiting_keys(self.db, device.id)
        if name is not None or clear_name:
            device.name = name
        await device_crud.add(self.db, device)
        return DeviceIdentity(id=device.id, status=device.status, pending=False)

    async def _issue_claim_code(self, holder: Device | DeviceWaitingKey) -> ClaimCode:
        """A fresh code on the device (or its waiting key), written now. A code another transaction drew and has
        not committed is not seen by the draw, so a clash on the unique index is drawn again,
        each attempt in its own savepoint."""
        for attempt in range(REGISTER_ATTEMPTS):
            issued = ClaimCode(
                claim_code=await self._unused_claim_code(),
                claim_code_expires_at=_now() + CLAIM_CODE_TTL,
            )
            try:
                async with self.db.begin_nested():
                    holder.claim_code = issued.claim_code
                    holder.claim_code_expires_at = issued.claim_code_expires_at
                    await device_crud.add(self.db, holder)
            except IntegrityError:
                if attempt == REGISTER_ATTEMPTS - 1:
                    raise
                continue
            return issued
        raise RuntimeError("unreachable: the last attempt returns or raises")

    async def _unused_claim_code(self) -> str:
        """A code no device holds. 32^6 codes against a handful of devices: a clash is rare,
        and ten draws in a row clashing means the table is not what this assumes."""
        for _ in range(CLAIM_CODE_DRAWS):
            code = _new_claim_code()
            if not await device_crud.claim_code_taken(self.db, code):
                return code
        raise RuntimeError("no unused claim code in 10 draws")
