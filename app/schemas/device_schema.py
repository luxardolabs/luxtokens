"""The device API's bodies (docs/API.md, "Device API"): what a desk display sends and is answered.

Field names follow luxwx's e-ink API, so its firmware state machine reads them unchanged.
"""

import re
import unicodedata
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

from app.models.enum_model import (
    DevicePage,
    DeviceStatus,
    HardwareModel,
    NightMode,
    ResetReason,
    ThemeScheme,
    TimeFormat,
)

_MAC = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
# Readings outside these are a sensor's or a buffer's garbage: stored as null, the rest kept.
BATTERY_VOLTS = (2.0, 5.5)
RSSI_DBM = (-120, 0)
# A counter past BIGINT is a garbage reading (an unsigned buffer read as a count): stored as null.
COUNTER_MAX = 2**63 - 1
MAX_ERRORS = 20
# The screens a report times: the latest measurement of each screen shown since boot.
MAX_PAGE_FRAMES = 16
MAX_SCREEN = 255
# Unicode categories no device string holds: control characters (C0 and C1, NUL, tab and newline
# among them), lone surrogates (JSON can carry one, UTF-8 cannot), and line and paragraph
# separators.
REFUSED_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})
# A crash's log lines the server keeps: the first MAX_CRASH_LINES, each cut at MAX_CRASH_LINE.
# The display sends at most 32 of 160; more is kept short, never refused (docs/API.md, "crash").
MAX_CRASH_LINES = 64
MAX_CRASH_LINE = 256


def no_control_chars(value: str) -> str:
    """Refuse a string holding a character of REFUSED_CATEGORIES: PostgreSQL cannot store a NUL
    or a surrogate in TEXT or JSONB, and the rest would reach the admin pages and logs as
    terminal escapes or broken lines."""
    if any(unicodedata.category(c) in REFUSED_CATEGORIES for c in value):
        raise ValueError("must not contain control characters or lone surrogates")
    return value


def _utc(value: datetime | None) -> datetime | None:
    """A device's time in UTC; one sent without a zone is UTC (docs/API.md)."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    try:
        return value.astimezone(UTC)
    except OverflowError:
        raise ValueError("is outside the years UTC can hold") from None


# Every string a device sends.
DeviceText = Annotated[str, AfterValidator(no_control_chars)]


class DeviceRegisterRequest(BaseModel):
    """A device registering itself (first boot, or after a 401)."""

    mac_address: str = Field(min_length=17, max_length=17)
    hardware_model: HardwareModel
    firmware_version: DeviceText = Field(min_length=1, max_length=50)

    @field_validator("mac_address")
    @classmethod
    def _real_mac(cls, value: str) -> str:
        """A unicast MAC a real network interface has: an uninitialised firmware buffer yields
        well-formed MACs (all zeros, half zeros) that would each make a phantom device."""
        if not _MAC.fullmatch(value):
            raise ValueError("mac_address must read AA:BB:CC:DD:EE:FF")
        octets = [int(part, 16) for part in value.split(":")]
        if all(o == 0 for o in octets) or all(o == 0xFF for o in octets):
            raise ValueError("mac_address is all zeros or broadcast")
        if octets[0] & 0x01:
            raise ValueError("mac_address is multicast")
        if octets[:3] == [0, 0, 0] or octets[3:] == [0, 0, 0]:
            raise ValueError("mac_address has 3 zero bytes at one end")
        return value.upper()


class DeviceRegistration(BaseModel):
    """A registration's answer. `api_key` is shown here once and never again."""

    device_id: uuid.UUID
    api_key: str
    claim_code: str
    claim_code_expires_at: datetime


class ClaimCode(BaseModel):
    """A fresh claim code for an unclaimed device."""

    claim_code: str
    claim_code_expires_at: datetime


class Brightness(BaseModel):
    """Backlight percent by day and by night; night runs from `night_start_hour` to
    `night_end_hour`, local time."""

    day: int = Field(ge=0, le=100)
    night: int = Field(ge=0, le=100)
    night_start_hour: int = Field(ge=0, le=23)
    night_end_hour: int = Field(ge=0, le=23)


class Theme(BaseModel):
    """The web page's theme pack and scheme the device draws with."""

    pack: str
    scheme: ThemeScheme


class DeviceConfig(BaseModel):
    """What a device shows and how often it reads, from its config call."""

    device_id: uuid.UUID
    status: DeviceStatus
    name: str | None
    # Shown in place of the pages when the device is not active.
    message: str | None
    # Set only while the device is unclaimed.
    claim_code: str | None
    claim_code_expires_at: datetime | None
    pages: list[DevicePage]
    # Seconds between a page's reads while it is on screen.
    page_seconds: dict[DevicePage, int]
    # Seconds a page stays on screen, for the pages given their own; the rest follow
    # rotate_seconds.
    page_show_seconds: dict[DevicePage, int]
    brightness: Brightness
    theme: Theme
    # The pack and scheme's colors: CSS variable name (no leading `--`) → "#rrggbb".
    palette: dict[str, str]
    # Every pack the stylesheet has, in its order: what the display's gear panel offers.
    theme_packs: list[str]
    timezone: str
    timezone_offset_minutes: int
    server_time_utc: datetime
    config_seconds: int
    # How long a page not in page_show_seconds stays before the next one; 0: until the
    # device is swiped.
    rotate_seconds: int
    # Whether the display draws its countdown line (the page's show time, filling along its
    # bottom edge) while the rotation turns: its playlist's setting, true without one.
    show_countdown: bool
    # How the display writes a time of day: 12-hour with AM/PM, or 24-hour.
    time_format: TimeFormat
    # What it does in its night hours: dim, off, clock or red_clock.
    night_mode: NightMode
    # Whether its clock flips its digits like a split-flap clock when the time changes.
    clock_flip: bool
    # Set only when the device should update to this firmware now.
    firmware_version: str | None
    firmware_url: str | None
    firmware_md5: str | None
    # The version of these settings: every usage answer carries the current one, and the
    # display reads its config again when the two differ.
    config_version: str


class DeviceError(BaseModel):
    """One error the device reports."""

    code: DeviceText = Field(max_length=50)
    detail: DeviceText = Field(default="", max_length=200)
    # When it happened, as the device's clock read it, in UTC; null when it does not know.
    at: Annotated[datetime | None, AfterValidator(_utc)] = None


# A count or a duration in ms a device measured: a whole number, never negative.
FrameCount = Annotated[StrictInt, Field(ge=0, le=COUNTER_MAX)]


class PageFrames(BaseModel):
    """One screen's frame timings, as the display measured them (docs/API.md, "page_frames")."""

    # The firmware's screen number, a byte: the read orders screens by it as a number.
    screen: Annotated[StrictInt, Field(ge=0, le=MAX_SCREEN)]
    # The page it draws; null for a screen that is no page, or one this server does not know.
    page: DevicePage | None = None
    # The first full draw, timed before the page's animations start.
    first_ms: FrameCount
    # What painting it holds the display's loop for, touch and drawing waiting: the paint of its
    # latest show, and the longest of any paint while it was up.
    paint_ms: FrameCount | None = None
    paint_longest_ms: FrameCount | None = None
    # The entry window: its length, frames drawn, longest frame, time spent drawing, and longest
    # time from one frame drawn to the next (0 with fewer than two). The display sends them once the window has closed; a page with no entry motion never opens one.
    entry_ms: FrameCount | None = None
    frames: FrameCount | None = None
    longest_ms: FrameCount | None = None
    drawing_ms: FrameCount | None = None
    gap_ms: FrameCount | None = None
    # The latest flip of the flip clock (the clock page with clock_flip on): its window, frames
    # drawn, longest frame, and time spent drawing. Sent once a flip has run.
    flip_ms: FrameCount | None = None
    flip_frames: FrameCount | None = None
    flip_longest_ms: FrameCount | None = None
    flip_drawing_ms: FrameCount | None = None

    @field_validator("page", mode="before")
    @classmethod
    def _known_page(cls, value: object) -> object:
        """A page a later firmware has and this server does not is not a bad entry."""
        known = isinstance(value, str) and value in {p.value for p in DevicePage}
        return value if known else None


def _page_frames(value: object) -> list[PageFrames] | None:
    """The entries of a report's page_frames that are well formed, one per screen (the last sent
    wins), at most MAX_PAGE_FRAMES of them; None when the field is not a list. A bad entry is
    dropped, never the report: the timings are a measurement, not the report's purpose."""
    if not isinstance(value, list):
        return None
    by_screen: dict[int, PageFrames] = {}
    for entry in value:
        # swallowed-exceptions: the device API's contract drops a malformed entry, as it nulls a
        # garbage reading (docs/API.md); a display re-sends every screen's timings each report.
        try:
            frames = PageFrames.model_validate(entry)
        except ValidationError:
            continue
        by_screen.pop(frames.screen, None)
        by_screen[frames.screen] = frames
    return list(by_screen.values())[-MAX_PAGE_FRAMES:]


class DeviceCrash(BaseModel):
    """The crash a display holds until the server has stored it: its crash handler's log lines."""

    lines: list[str]


def _crash_line(value: str) -> str:
    """A crash log line as stored: the characters PostgreSQL or a terminal cannot take removed,
    cut at MAX_CRASH_LINE."""
    kept = "".join(
        c for c in value if unicodedata.category(c) not in REFUSED_CATEGORIES
    )
    return kept[:MAX_CRASH_LINE]


def _crash(value: object) -> DeviceCrash | None:
    """A report's crash as stored: its first MAX_CRASH_LINES string lines, each cleaned and cut;
    None when the field is not an object holding a `lines` list. A long or odd crash is kept
    short, never refused: a refused report is never answered crash_stored, so the display would
    send the same crash with every report from then on."""
    if not isinstance(value, dict) or not isinstance(value.get("lines"), list):
        return None
    lines = [_crash_line(line) for line in value["lines"] if isinstance(line, str)]
    return DeviceCrash(lines=lines[:MAX_CRASH_LINES])


class DeviceTelemetryIn(BaseModel):
    """A device's report; every field optional, an out-of-range reading kept as null."""

    firmware_version: DeviceText | None = Field(default=None, max_length=50)
    wifi_rssi: int | None = None
    battery_voltage: float | None = None
    # USB power present, the charger charging, the VSYS_PG pin high (on battery); only a JSON
    # true or false is a reading.
    on_ac: bool | None = None
    is_charging: bool | None = None
    vsys_pg: bool | None = None
    free_heap_bytes: int | None = None
    min_heap_bytes: int | None = None
    uptime_seconds: int | None = None
    wake_reason: DeviceText | None = Field(default=None, max_length=20)
    firmware_updated: bool = False
    # The page on screen when the report was sent; an id this server does not know is null.
    current_page: DevicePage | None = None
    # The newest MAX_ERRORS kept: a device back from an outage reports every failed cycle.
    errors: list[DeviceError] = Field(default_factory=list)
    # Each screen's frame timings since boot; null when the report has none.
    page_frames: list[PageFrames] | None = None
    # Why the display last restarted; one this server does not know is null.
    reset_reason: ResetReason | None = None
    # The crash the display holds until a report carrying it is stored (answered crash_stored).
    crash: DeviceCrash | None = None

    @field_validator("page_frames", mode="before")
    @classmethod
    def _good_page_frames(cls, value: object) -> object:
        return _page_frames(value)

    @field_validator("reset_reason", mode="before")
    @classmethod
    def _known_reset_reason(cls, value: object) -> object:
        """A reason a later firmware names and this server does not is not a bad report."""
        known = isinstance(value, str) and value in {r.value for r in ResetReason}
        return value if known else None

    @field_validator("crash", mode="before")
    @classmethod
    def _kept_crash(cls, value: object) -> object:
        return _crash(value)

    @field_validator("current_page", mode="before")
    @classmethod
    def _known_page(cls, value: object) -> object:
        """A page a later firmware has and this server does not is not a bad report."""
        known = isinstance(value, str) and value in {p.value for p in DevicePage}
        return value if known else None

    @field_validator("errors", mode="before")
    @classmethod
    def _newest_errors(cls, value: object) -> object:
        if isinstance(value, list) and len(value) > MAX_ERRORS:
            return value[-MAX_ERRORS:]
        return value

    @field_validator("on_ac", "is_charging", "vsys_pg", mode="before")
    @classmethod
    def _only_a_boolean(cls, value: object) -> object:
        """A 1, a "true" or anything but a JSON boolean is no reading: stored as null."""
        return value if isinstance(value, bool) else None

    @field_validator(
        "wifi_rssi",
        "battery_voltage",
        "free_heap_bytes",
        "min_heap_bytes",
        "uptime_seconds",
        mode="before",
    )
    @classmethod
    def _no_boolean_reading(cls, value: object) -> object:
        """A JSON true or false is no reading: stored as null, not as 1 or 0."""
        return None if isinstance(value, bool) else value

    @model_validator(mode="after")
    def _nullify_out_of_range(self) -> Self:
        """A reading no real device produces is not stored as if it were one."""
        if self.battery_voltage is not None and not (
            BATTERY_VOLTS[0] <= self.battery_voltage <= BATTERY_VOLTS[1]
        ):
            self.battery_voltage = None
        if self.wifi_rssi is not None and not (
            RSSI_DBM[0] <= self.wifi_rssi <= RSSI_DBM[1]
        ):
            self.wifi_rssi = None
        if (
            self.free_heap_bytes is not None
            and not 0 <= self.free_heap_bytes <= COUNTER_MAX
        ):
            self.free_heap_bytes = None
        if (
            self.min_heap_bytes is not None
            and not 0 <= self.min_heap_bytes <= COUNTER_MAX
        ):
            self.min_heap_bytes = None
        if (
            self.uptime_seconds is not None
            and not 0 <= self.uptime_seconds <= COUNTER_MAX
        ):
            self.uptime_seconds = None
        return self


class Ack(BaseModel):
    """A write the server took."""

    status: Literal["ok"] = "ok"


class TelemetryAck(Ack):
    """A report the server took: `crash_stored` is true only when the report carried a crash
    and the server stored it, the one answer on which the display clears its crash."""

    crash_stored: bool = False


class DeviceSummary(BaseModel):
    """One device as the admin's list shows it."""

    id: uuid.UUID
    name: str | None
    mac_address: str
    status: DeviceStatus
    firmware_version: str | None
    wifi_rssi: int | None
    last_seen_at: datetime | None
    claimed_at: datetime | None
    # The playlist it shows; none: the standard screens.
    playlist_name: str | None


class ClaimPreview(BaseModel):
    """What the claim page shows about the display holding a code, before the admin claims it:
    what it reports itself to be, never its readings or its key."""

    mac_address: str
    hardware_model: HardwareModel
    firmware_version: str | None
    # A claimed display that registered again (a factory flash) keeps its name and pages.
    name: str | None
    registered_again: bool
    # When the display last asked for this code: each ask keeps the code alive.
    code_asked_at: datetime | None


class DeviceIdentity(BaseModel):
    """The device a request's key proved: what the routes need to know about it."""

    id: uuid.UUID
    status: DeviceStatus
    # The key is a pending one (a registration no admin has claimed, of a claimed device or
    # beside a newer one).
    pending: bool
    # The waiting key it is, when a newer registration holds the device's own place for one.
    waiting_key_id: uuid.UUID | None = None
    # The version of the settings its config call would answer, on the usage reads' path
    # (authenticate_reader); None where a route does not need it.
    config_version: str | None = None


class PanelBrightness(BaseModel):
    """The brightness a display's gear panel sets: either level, 0-100 (0 turns the screen off).
    The night hours are Admin's."""

    model_config = {"extra": "forbid"}

    # Whole JSON numbers only: a string ("55") or a boolean (true, read as 1) is refused.
    day: int | None = Field(default=None, ge=0, le=100, strict=True)
    night: int | None = Field(default=None, ge=0, le=100, strict=True)


class PanelTheme(BaseModel):
    """The theme a display's gear panel sets: a pack the stylesheet has, and a scheme."""

    model_config = {"extra": "forbid"}

    pack: str | None = Field(default=None, max_length=40)
    scheme: ThemeScheme | None = None


class PanelSettings(BaseModel):
    """What a display may change on itself (PATCH /devices/{id}/settings): its brightness and
    its theme, nothing else. A field left out (or null) keeps its stored value; a body that sets
    nothing is refused."""

    model_config = {"extra": "forbid"}

    brightness: PanelBrightness | None = None
    theme: PanelTheme | None = None

    @model_validator(mode="after")
    def sets_something(self) -> Self:
        levels = self.brightness or PanelBrightness()
        theme = self.theme or PanelTheme()
        if all(v is None for v in (levels.day, levels.night, theme.pack, theme.scheme)):
            raise ValueError("set the brightness, the theme or both")
        return self


class DeviceSettings(BaseModel):
    """What an admin sets on a display (its edit page): the config answer carries each one.
    `playlist_id` is the playlist it shows; none: the standard screens."""

    name: str | None
    playlist_id: uuid.UUID | None
    brightness: Brightness
    theme: Theme
    auto_update: bool
    time_format: TimeFormat = TimeFormat.TWELVE
    night_mode: NightMode = NightMode.DIM
    clock_flip: bool = False


class PlaylistSettings(BaseModel):
    """A playlist as an admin sets it (its edit page): its name; `pages`, the screens in the
    order shown, each once; `page_seconds`, a refresh cadence for each; `page_show_seconds`, a
    show time for each one given its own (the others follow `rotate_seconds`);
    `show_countdown`, whether the display draws its countdown line."""

    name: str
    pages: list[DevicePage] = Field(min_length=1)
    page_seconds: dict[DevicePage, int]
    page_show_seconds: dict[DevicePage, int] = Field(default_factory=dict)
    rotate_seconds: int = Field(ge=0, le=3600)
    show_countdown: bool = True

    @field_validator("pages")
    @classmethod
    def _each_page_once(cls, pages: list[DevicePage]) -> list[DevicePage]:
        if len(set(pages)) != len(pages):
            raise ValueError("a page is listed once")
        return pages

    @field_validator("page_seconds")
    @classmethod
    def _cadence_in_range(cls, cadence: dict[DevicePage, int]) -> dict[DevicePage, int]:
        if any(not 1 <= s <= 3600 for s in cadence.values()):
            raise ValueError("a page refreshes every 1 to 3600 seconds")
        return cadence

    @field_validator("page_show_seconds")
    @classmethod
    def _show_time_in_range(cls, show: dict[DevicePage, int]) -> dict[DevicePage, int]:
        if any(not 1 <= s <= 3600 for s in show.values()):
            raise ValueError("a page shows for 1 to 3600 seconds")
        return show


class Playlist(BaseModel):
    """A playlist as its page and a display's page show it: what it holds, as the config answer
    reads it (a stored value out of range clamped)."""

    id: uuid.UUID
    settings: PlaylistSettings


class PlaylistSummary(BaseModel):
    """One playlist as the Playlists list shows it."""

    id: uuid.UUID
    name: str
    screens: int
    displays: int
    created_at: datetime


class DeviceReading(BaseModel):
    """One telemetry report as the settings page lists it."""

    time: datetime
    firmware_version: str | None
    wifi_rssi: int | None
    battery_voltage: float | None
    free_heap_bytes: int | None
    min_heap_bytes: int | None
    uptime_seconds: int | None
    wake_reason: str | None
    firmware_updated: bool
    current_page: str | None
    errors: list[dict[str, str | None]]


class PageFramesReading(PageFrames):
    """A screen's latest timings, and the time of the report that carried them."""

    reported_at: datetime


class DevicePageFrames(BaseModel):
    """A display's latest timings per screen while it ran one firmware version
    (`make device-frames`); `firmware_version` is null for a display that never reported one."""

    id: uuid.UUID
    name: str | None
    firmware_version: str | None
    screens: list[PageFramesReading]


class StoredCrash(BaseModel):
    """A display's crash as a report stored it, with the build that sent it. Its addresses are
    that build's unless its lines say a different build captured it (a crash held through an
    update or a rollback): then they are the build that ran before the start that followed it."""

    reported_at: datetime
    firmware_version: str | None
    lines: list[str]


class DeviceBoot(BaseModel):
    """A start of a display's: the first report after it, and why the display restarted."""

    reported_at: datetime
    reset_reason: ResetReason | None
    firmware_version: str | None
    uptime_seconds: int | None


class DeviceCrashes(BaseModel):
    """A display's last crash and its recent starts, newest first (`make device-crashes`)."""

    id: uuid.UUID
    name: str | None
    last_crash: StoredCrash | None
    boots: list[DeviceBoot]


class DeviceDetail(BaseModel):
    """A display as its settings page shows it: what it is, its settings, its latest readings
    and its recent reports, newest first. Never its key."""

    id: uuid.UUID
    mac_address: str
    hardware_model: HardwareModel
    status: DeviceStatus
    claimed_at: datetime | None
    firmware_version: str | None
    wifi_rssi: int | None
    battery_voltage: float | None
    on_ac: bool | None
    is_charging: bool | None
    uptime_seconds: int | None
    last_seen_at: datetime | None
    # A registration no admin has claimed yet waits on this display.
    pending_claim: bool
    # The page on screen at the last report that named one, and that report's time.
    current_page: DevicePage | None
    current_page_at: datetime | None
    settings: DeviceSettings
    # The playlist it shows; none: the standard screens (`screens` holds them either way).
    playlist: Playlist | None
    screens: PlaylistSettings
    readings: list[DeviceReading]
