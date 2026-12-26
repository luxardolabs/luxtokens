"""The admin's pages behind the sign-in (docs/API.md, "Admin"): the device list and the claim
page a display's QR code opens."""

import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import FormData

from app.models.enum_model import (
    DevicePage,
    DeviceStatus,
    HardwareModel,
    NightMode,
    ThemeScheme,
    TimeFormat,
    UpdateState,
)
from app.schemas.admin_schema import ClaimDone, ClaimPage, DeviceDone, DevicePageView
from app.schemas.device_schema import (
    Brightness,
    ClaimPreview,
    DeviceDetail,
    DeviceReading,
    DeviceSettings,
    Theme,
)
from app.services.core import install_core_service
from app.services.core.device_core_service import (
    CLAIM_CODE_LENGTH,
    CONFIG_SECONDS,
    NAME_MAX,
    PLAYLIST_GONE,
    SETTINGS_FIELDS,
    STANDARD_SCREENS_NAME,
    DeviceCoreService,
    DeviceStateError,
    normalize_claim_code,
    theme_packs,
)
from app.services.core.firmware_core_service import FirmwareCoreService
from app.services.core.playlist_core_service import PlaylistCoreService
from app.services.core.usage_core_service import utc_now
from app.services.views.chart_view_service import hour12

# What the firmware page says of each display's standing.
UPDATE_STATE_LABELS = {
    UpdateState.CURRENT: "Up to date",
    UpdateState.OFFERED: "Updating: offered when it next checks in",
    UpdateState.AUTO_UPDATE_OFF: "Auto-update off",
    UpdateState.NEEDS_USB_FLASH: "Too old to update over WiFi: reinstall it from the USB page",
    UpdateState.NOT_ACTIVE: "Not claimed or turned off",
    UpdateState.NO_FIRMWARE: "No firmware for its model",
}

# The claim page's copy (luxwx's claim flow, device_settings_view_service.py).
CONFIRM_PREFILLED_CODE = (
    "Check the code matches the one on your display, then tick the box to confirm"
)
FROM_LINK_WARNING = (
    "This code came from a link. Only claim a display you set up yourself: if someone sent you "
    "this code or a link to it, your usage would show on their screen."
)
UNKNOWN_CODE = (
    "No display is showing that code. Check it against the screen and try again."
)
CODE_LENGTH_ERROR = f"Enter the {CLAIM_CODE_LENGTH}-character code on the display"
NAME_ERROR = f"A name is 1 to {NAME_MAX} characters, at least one of them visible"


# The settings page's names for the screens.
PAGE_LABELS = {
    DevicePage.OVERVIEW: "Overview",
    DevicePage.SESSIONS: "Sessions",
    DevicePage.REQUESTS: "Requests",
    DevicePage.BREAKDOWN: "Breakdown",
    DevicePage.HOSTS: "Hosts",
    DevicePage.TODAY: "Today",
    DevicePage.TRENDS: "Trends",
    DevicePage.SPARK: "Spend chart (big card)",
    DevicePage.NOW: "Now (big card)",
    DevicePage.MONTH: "Month (big card)",
    DevicePage.INSIGHTS: "Insights",
    DevicePage.CLOCK: "Clock",
}
# What Admin's landing says once the claim page sent the admin there (?claimed=<id>).
CLAIMED_NOTICE = "Claimed {name}: it shows its playlist within 15 seconds."

# What the page says after each change (?done=…).
DONE_NOTICES = {
    "saved": "Saved: the display reads its settings within five minutes.",
    "enabled": "Turned on: the display shows usage within five minutes.",
    "disabled": "Turned off: the display shows its message within five minutes.",
    "key": (
        "Its key is replaced: the display connects again and shows a claim code. Claim it "
        "to bring it back with these settings."
    ),
}
NO_PAGE_ERROR = "Turn on at least one screen"
CONFIRM_ERROR = "Press the button again to confirm"


def _whole(form: Mapping[str, str], key: str, label: str, errors: list[str]) -> int:
    """The form's whole number `key`; a missing or malformed one adds its error and is 0."""
    raw = form.get(key, "").strip()
    try:
        return int(raw)
    except ValueError:
        errors.append(f"{label}: enter a whole number")
        return 0


def refusals(refused: ValueError, labels: Mapping[str, str]) -> list[str]:
    """A refused value's messages, one per field, as the page shows them: each opens with its
    field's name on the page (`labels`, by the model's own)."""
    if not isinstance(refused, ValidationError):
        return [str(refused)]
    said = []
    for e in refused.errors():
        message = str(e["msg"]).removeprefix("Value error, ")
        label = labels.get(str(e["loc"][0])) if e["loc"] else None
        said.append(message if label is None else f"{label}: {message}")
    return said


# The edit page's names for its numbers, by the field of Brightness each is read into.
BRIGHTNESS_LABELS = {
    "day": "Day brightness",
    "night": "Night brightness",
    "night_start_hour": "Night starts",
    "night_end_hour": "Night ends",
}


def _origin(request: Request) -> str:
    """The address the browser called (scheme and host, no trailing slash), as the device API
    builds an update's link."""
    return str(request.base_url).rstrip("/")


def _subtitle(name: str | None, model: str) -> str:
    """A display page's subtitle (docs/DESIGN.md §6): its model under its name; a display with no
    name has its MAC address as its title, so the subtitle says it has none."""
    return f"{model.upper()} display" if name else "a display not named yet"


def _no_display() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "no such display")


# A form field's longest value: the settings form holds names, numbers and ids.
FORM_VALUE_MAX = 256
# The edit form's hidden fields: each of SETTINGS_FIELDS as the page was drawn.
DRAWN = "drawn_"
# Its checkboxes: an unticked one posts nothing.
CHECKBOXES = ("clock_flip", "auto_update")


def _text_fields(form: FormData) -> dict[str, str]:
    """The posted form's text fields, each cut to FORM_VALUE_MAX (a file field is dropped)."""
    return {
        key: value[:FORM_VALUE_MAX]
        for key, value in form.multi_items()
        if isinstance(value, str)
    }


def _signal(rssi: int | None) -> str:
    """A WiFi signal in words, on _signal_color's thresholds."""
    if rssi is None:
        return "–"
    if rssi > -50:
        return "strong"
    return "fair" if rssi > -70 else "weak"


def _error(error: dict[str, str | None]) -> str:
    """A reported error as the page says it: its detail, else its code in words."""
    return error.get("detail") or (error.get("code") or "").replace("_", " ")


def _volts(voltage: float | None) -> str:
    return "–" if voltage is None else f"{voltage:.2f} V"


def _power(on_ac: bool | None, is_charging: bool | None) -> str | None:
    """A display's power as its battery tile says it: what it runs on and whether it charges;
    None when it has sent neither."""
    parts = []
    if on_ac is not None:
        parts.append("On USB" if on_ac else "On battery")
    if is_charging is not None:
        parts.append("charging" if is_charging else "not charging")
    if not parts:
        return None
    text = ", ".join(parts)
    return text[0].upper() + text[1:]


def _kilobytes(size: int | None) -> str:
    return "–" if size is None else f"{round(size / 1024)} KB"


def _uptime(seconds: int | None) -> str:
    """Seconds as the largest whole units that read well: 45s, 12m, 3h 20m, 2d 4h."""
    if seconds is None:
        return "–"
    minutes, hours, days = seconds // 60, seconds // 3600, seconds // 86400
    if days:
        return f"{days}d {hours % 24}h"
    if hours:
        return f"{hours}h {minutes % 60}m"
    return f"{minutes}m" if minutes else f"{seconds}s"


def _reading_row(r: DeviceReading) -> dict[str, Any]:
    """One report as the page's table shows it."""
    return {
        "time": r.time,
        "firmware": (r.firmware_version or "–")
        + (" (updated)" if r.firmware_updated else ""),
        "wifi": _signal(r.wifi_rssi),
        "battery": _volts(r.battery_voltage),
        "free_heap": _kilobytes(r.free_heap_bytes),
        "min_heap": _kilobytes(r.min_heap_bytes),
        "uptime": _uptime(r.uptime_seconds),
        "wake": r.wake_reason or "–",
        "screen": PAGE_LABELS.get(DevicePage(r.current_page), "–")
        if r.current_page in {p.value for p in DevicePage}
        else "–",
        "errors": "; ".join(filter(None, map(_error, r.errors))) or "–",
    }


# A display calls for its config every CONFIG_SECONDS: one heard from within three of those is
# online (luxwx's online / offline), one heard from before that is offline.
ONLINE_WITHIN = timedelta(seconds=3 * CONFIG_SECONDS)


def _state(status: DeviceStatus, last_seen_at: datetime | None) -> dict[str, str]:
    """A display's state as the pages show it: a key, a label, the banner's line, and its
    semantic color, badge variant and icon."""
    if status is DeviceStatus.UNCLAIMED:
        return {
            "key": "unclaimed",
            "label": "Waiting to be claimed",
            "line": "Waiting to be claimed: it shows a claim code",
            "color": "warning",
            "badge": "warning",
            "icon": "qr-code",
        }
    if status is DeviceStatus.DISABLED:
        return {
            "key": "off",
            "label": "Turned off",
            "line": "Turned off: it shows a message and reads no usage",
            "color": "neutral",
            "badge": "default",
            "icon": "pause-circle",
        }
    if last_seen_at is not None and utc_now() - last_seen_at <= ONLINE_WITHIN:
        return {
            "key": "online",
            "label": "Online",
            "line": "Online",
            "color": "success",
            "badge": "success",
            "icon": "check-circle",
        }
    return {
        "key": "offline",
        "label": "Offline",
        "line": "Offline: not heard from in the last 15 minutes",
        "color": "danger",
        "badge": "danger",
        "icon": "exclamation-triangle",
    }


def _signal_color(rssi: int | None) -> str:
    """A WiFi signal's semantic color (luxwx's thresholds): strong, fair, weak, unknown."""
    if rssi is None:
        return "neutral"
    if rssi > -50:
        return "success"
    return "warning" if rssi > -70 else "danger"


def _seconds(seconds: int) -> str:
    """A screen's time: whole minutes as minutes, else seconds; 0 is until swiped."""
    if seconds == 0:
        return "until swiped"
    if seconds % 60 == 0:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def _fact(
    label: str, value: str, mono: bool = False, time: datetime | None = None
) -> dict[str, Any]:
    """One row of a display's details: a label and its value (set in monospace for an id), or
    a time shown as how long ago."""
    return {"label": label, "value": value, "mono": mono, "time": time}


CLOCK_LABELS = {
    TimeFormat.TWELVE: "12-hour (2:30 PM)",
    TimeFormat.TWENTY_FOUR: "24-hour (14:30)",
}
# What a display does in its night hours, as the edit page offers it.
NIGHT_LABELS = {
    NightMode.DIM: "Dim",
    NightMode.OFF: "Off",
    NightMode.CLOCK: "Show the clock",
    NightMode.RED_CLOCK: "Show the clock in red",
}
# The firmware card's color for each standing.
UPDATE_STATE_TONES = {
    UpdateState.CURRENT: "success",
    UpdateState.OFFERED: "brand",
    UpdateState.AUTO_UPDATE_OFF: "warning",
    UpdateState.NEEDS_USB_FLASH: "danger",
    UpdateState.NOT_ACTIVE: "neutral",
    UpdateState.NO_FIRMWARE: "neutral",
}
# A card tone as a badge variant (macros/badges.html has no "neutral": its plain one is
# "default").
_BADGE_OF_TONE = {
    "success": "success",
    "brand": "brand",
    "warning": "warning",
    "danger": "danger",
    "neutral": "default",
}


def _megabytes(size: int | None) -> str:
    return "–" if size is None else f"{size / 1048576:.1f} MB"


class AdminViewService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self._devices = DeviceCoreService(db)

    @staticmethod
    def _links(request: Request) -> dict[str, Any]:
        return {
            "claim_url": str(request.app.url_path_for("admin.devices.claim")),
            "verify_url": str(request.app.url_path_for("admin.devices.claim_verify")),
            "firmware_page_url": str(request.app.url_path_for("admin.firmware")),
        }

    async def landing_context(self, request: Request) -> tuple[bool, dict[str, Any]]:
        """Admin's landing: with exactly one display, that display's page (True), the claim
        page's message on it; with none or two and more, the display list (False)."""
        devices = await self._devices.list_devices()
        if len(devices) != 1:
            return False, await self.index_context(request)
        only = devices[0]
        context = await self.device_context(request, only.id)
        if request.query_params.get("claimed") == str(only.id):
            context["notice"] = CLAIMED_NOTICE.format(
                name=only.name or only.mac_address
            )
        return True, context

    async def index_context(self, request: Request) -> dict[str, Any]:
        """The display list (luxwx's device list): how many are online, then one row each with
        its playlist, signal, firmware, last call, state and its page. ``claimed`` is the
        display just claimed, when the claim page sent the admin here."""
        devices = await self._devices.list_devices()
        claimed = request.query_params.get("claimed")
        states = [_state(d.status, d.last_seen_at)["key"] for d in devices]
        rows = [
            {
                "name": d.name or "Unnamed display",
                "mac_address": d.mac_address,
                "playlist": d.playlist_name or STANDARD_SCREENS_NAME,
                "wifi": _signal(d.wifi_rssi),
                "wifi_color": _signal_color(d.wifi_rssi),
                "firmware": d.firmware_version or "–",
                "last_seen_at": d.last_seen_at,
                "status": _state(d.status, d.last_seen_at),
                "url": str(
                    request.app.url_path_for("admin.devices.detail", device_id=d.id)
                ),
                "edit_url": str(
                    request.app.url_path_for("admin.devices.edit", device_id=d.id)
                ),
            }
            for d in devices
        ]
        return {
            **self._links(request),
            "summary": {
                "total": len(rows),
                "online": states.count("online"),
                "offline": states.count("offline"),
            },
            "devices": rows,
            "install_url": str(request.app.url_path_for("admin.install")),
            "claimed_notice": next(
                (
                    CLAIMED_NOTICE.format(name=d.name or d.mac_address)
                    for d in devices
                    if str(d.id) == claimed
                ),
                None,
            ),
            "deleted": request.query_params.get("deleted") == "1",
        }

    async def firmware_context(self, request: Request) -> dict[str, Any]:
        """The firmware page: the builds in the firmware folder per model (the newest is the
        one offered) and each display's standing against it."""
        firmware = FirmwareCoreService()
        return {
            **self._links(request),
            "models": [
                {
                    "title": f"{model.value.upper()} versions",
                    "releases": [
                        {
                            "version": r.version,
                            "offered": "yes" if i == 0 else "–",
                            "ota_size": _megabytes(r.ota_bytes),
                            "factory_size": _megabytes(r.factory_bytes),
                            "built_at": r.built_at,
                        }
                        for i, r in enumerate(firmware.releases(model))
                    ],
                }
                for model in HardwareModel
            ],
            "displays": [
                {
                    "name": d.name or "Unnamed display",
                    "mac_address": d.mac_address,
                    "runs": d.firmware_version or "–",
                    "standing": UPDATE_STATE_LABELS[d.state],
                    "standing_badge": _BADGE_OF_TONE[UPDATE_STATE_TONES[d.state]],
                    "url": str(
                        request.app.url_path_for("admin.devices.detail", device_id=d.id)
                    ),
                }
                for d in await self._devices.firmware_states()
            ],
        }

    def claim_context(
        self, request: Request, code: str | None, error: str | None = None
    ) -> dict[str, Any]:
        """Step 1: the code field, filled from a display's QR link (``?code=``). A filled code
        is marked ``prefilled`` and must be confirmed against the screen before it is checked:
        a link someone sent can carry the code of a display that is theirs."""
        return {
            **self._links(request),
            "step": "code",
            "prefill_code": normalize_claim_code(code or "")[:CLAIM_CODE_LENGTH],
            "code_length": CLAIM_CODE_LENGTH,
            "error": error,
        }

    def _confirm_context(
        self,
        request: Request,
        code: str,
        display: ClaimPreview,
        name: str,
        prefilled: bool,
        error: str | None = None,
    ) -> dict[str, Any]:
        return {
            **self._links(request),
            "step": "confirm",
            "claim_code": normalize_claim_code(code),
            "display": display,
            "name": name,
            "name_max": NAME_MAX,
            "from_link_warning": FROM_LINK_WARNING if prefilled else None,
            "prefilled": prefilled,
            "error": error,
        }

    async def verify(
        self, request: Request, code: str, prefilled: bool, confirmed: bool
    ) -> ClaimPage:
        """Step 2: the display holding the code, to confirm before claiming it, and its name.
        A prefilled code is checked only once the admin confirmed it matches their screen."""
        if prefilled and not confirmed:
            return ClaimPage(
                context=self.claim_context(request, code, CONFIRM_PREFILLED_CODE),
                status_code=422,
            )
        if len(normalize_claim_code(code)) != CLAIM_CODE_LENGTH:
            return ClaimPage(
                context=self.claim_context(request, code, CODE_LENGTH_ERROR),
                status_code=422,
            )
        preview = await self._devices.claim_preview(code)
        if preview is None:
            return ClaimPage(
                context=self.claim_context(request, code, UNKNOWN_CODE),
                status_code=404,
            )
        return ClaimPage(
            context=self._confirm_context(
                request, code, preview, preview.name or "", prefilled
            )
        )

    async def claim(
        self, request: Request, code: str, name: str, prefilled: bool
    ) -> ClaimPage | ClaimDone:
        """Claim the display: it turns active and shows the usage screens after its next ask
        (within 15 seconds). A refused name shows the confirm step again; a code spent or
        expired meanwhile goes back to step 1."""
        preview = await self._devices.claim_preview(code)
        if preview is None:
            return ClaimPage(
                context=self.claim_context(request, None, UNKNOWN_CODE),
                status_code=404,
            )
        try:
            # The field was filled with the name the display had: emptied, it is to have none.
            claimed = await self._devices.claim(
                code, name.strip() or None, clear_name=True
            )
        except ValueError:
            return ClaimPage(
                context=self._confirm_context(
                    request, code, preview, name, prefilled, NAME_ERROR
                ),
                status_code=422,
            )
        if claimed is None:
            return ClaimPage(
                context=self.claim_context(request, None, UNKNOWN_CODE),
                status_code=404,
            )
        admin = request.app.url_path_for("admin.index")
        return ClaimDone(location=f"{admin}?claimed={claimed.id}")

    # ---- The browser installer ------------------------------------------------------------

    def install_context(self, request: Request) -> dict[str, Any]:
        """The install page: the build it flashes (the D1001's newest with a factory image) and
        whether the address the browser called can be written into the display."""
        model = HardwareModel.D1001
        release = FirmwareCoreService().installable(model)
        origin = _origin(request)
        return {
            **self._links(request),
            "release": release,
            "manifest_url": None
            if release is None
            else str(
                request.app.url_path_for(
                    "admin.install.manifest", model=model.value, version=release.version
                )
            ),
            "origin": origin,
            "origin_usable": install_core_service.server_url_usable(origin),
            "own_firmware_name": install_core_service.OWN_FIRMWARE_NAMES[model],
            # The USB image's size, as the page shows it.
            "factory_size": None
            if release is None or release.factory_bytes is None
            else f"{release.factory_bytes / 1048576:.1f} MB",
        }

    @staticmethod
    def install_manifest(request: Request, model: HardwareModel, version: str) -> bytes:
        """The manifest file for `version` of `model`, in ESP Web Tools' field names; 404
        unless it is the newest build with a factory image."""
        names = {"model": model.value, "version": version}
        found = install_core_service.offered_manifest(
            model,
            version,
            str(request.app.url_path_for("admin.install.factory", **names)),
            str(request.app.url_path_for("admin.install.block")),
        )
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such firmware")
        return found.model_dump_json(by_alias=True).encode()

    @staticmethod
    def install_factory(model: HardwareModel, version: str) -> bytes:
        """The factory image the manifest names; 404 once it is no longer the build to
        install."""
        image = FirmwareCoreService().factory_image(model, version)
        if image is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such firmware")
        return image

    @staticmethod
    def install_block(request: Request) -> bytes:
        """The config block naming the address the browser called; 404 for one a display would
        not take."""
        origin = _origin(request)
        if not install_core_service.server_url_usable(origin):
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "a display needs this server's https address"
            )
        return install_core_service.lxcfg_block(origin)

    # ---- A display's settings page ---------------------------------------------------------

    @staticmethod
    def _device_urls(request: Request, device_id: uuid.UUID) -> dict[str, str]:
        key = {"device_id": str(device_id)}
        path = request.app.url_path_for
        return {
            "device_url": str(path("admin.devices.detail", **key)),
            "edit_url": str(path("admin.devices.edit", **key)),
            "save_url": str(path("admin.devices.update", **key)),
            "enable_url": str(path("admin.devices.enable", **key)),
            "disable_url": str(path("admin.devices.disable", **key)),
            "key_url": str(path("admin.devices.new_key", **key)),
            "delete_url": str(path("admin.devices.delete", **key)),
        }

    @staticmethod
    def _playlist_url(request: Request, playlist_id: uuid.UUID | None) -> str | None:
        if playlist_id is None:
            return None
        return str(
            request.app.url_path_for(
                "admin.playlists.edit", playlist_id=str(playlist_id)
            )
        )

    def _view_context(
        self,
        request: Request,
        detail: DeviceDetail,
        firmware: dict[str, Any],
        action_error: str | None = None,
    ) -> dict[str, Any]:
        """A display's page (luxwx's display view): its state, health, settings, the screens
        its playlist shows (the one on screen marked), its firmware, reports and actions."""
        settings = detail.settings
        active = detail.status is DeviceStatus.ACTIVE
        urls = self._device_urls(request, detail.id)
        latest = detail.readings[0] if detail.readings else None
        screens = detail.screens
        return {
            **self._links(request),
            **urls,
            "device": detail,
            "title": settings.name or detail.mac_address,
            "subtitle": _subtitle(settings.name, detail.hardware_model.value),
            "status": _state(detail.status, detail.last_seen_at),
            "health": [
                {
                    "title": "WiFi",
                    "value": _signal(detail.wifi_rssi),
                    "icon": "wifi",
                    "color": _signal_color(detail.wifi_rssi),
                },
                {
                    "title": "Up for",
                    "value": _uptime(detail.uptime_seconds),
                    "icon": "clock",
                    "color": "brand" if detail.uptime_seconds else "neutral",
                },
                {
                    "title": "Free memory",
                    "value": _kilobytes(latest.free_heap_bytes if latest else None),
                    "icon": "cpu-chip",
                    "color": "brand"
                    if latest and latest.free_heap_bytes
                    else "neutral",
                },
                {
                    "title": "Battery",
                    "value": _volts(detail.battery_voltage),
                    "icon": "bolt",
                    "color": "brand" if detail.battery_voltage else "neutral",
                    "subtitle": _power(detail.on_ac, detail.is_charging),
                },
            ],
            "details": [
                _fact("Name", settings.name or "–"),
                _fact("Model", detail.hardware_model.value.upper()),
                _fact("MAC address", detail.mac_address, mono=True),
                _fact("Claimed", "not yet", time=detail.claimed_at),
                _fact(
                    "Theme",
                    f"{settings.theme.pack.title()}, {settings.theme.scheme.value}",
                ),
                _fact("Clock", CLOCK_LABELS[settings.time_format]),
                _fact("Flip clock", "on" if settings.clock_flip else "off"),
                _fact(
                    "Brightness",
                    f"{settings.brightness.day}% by day, "
                    f"{settings.brightness.night}% at night",
                ),
                _fact(
                    "Night",
                    f"{hour12(settings.brightness.night_start_hour)} to "
                    f"{hour12(settings.brightness.night_end_hour)}",
                ),
                _fact("At night", NIGHT_LABELS[settings.night_mode]),
            ],
            "playlist_name": screens.name,
            "playlist_url": self._playlist_url(
                request, detail.playlist.id if detail.playlist else None
            ),
            "playlists_url": str(request.app.url_path_for("admin.playlists")),
            "screens": [
                {
                    "position": i + 1,
                    "label": PAGE_LABELS[page],
                    "shows_for": _seconds(
                        screens.page_show_seconds.get(page, screens.rotate_seconds)
                    ),
                    "refresh": _seconds(screens.page_seconds[page]),
                    "current": page is detail.current_page,
                }
                for i, page in enumerate(screens.pages)
            ],
            "current_at": detail.current_page_at if detail.current_page else None,
            "current_elsewhere": (
                PAGE_LABELS[detail.current_page]
                if detail.current_page is not None
                and detail.current_page not in screens.pages
                else None
            ),
            "firmware": firmware,
            "readings": [_reading_row(r) for r in detail.readings],
            "claimed": detail.status is not DeviceStatus.UNCLAIMED,
            "toggle": {
                "url": urls["disable_url" if active else "enable_url"],
                "label": "Turn off" if active else "Turn on",
                "note": (
                    "Turned off, the display shows a message and reads no usage."
                    if active
                    else "This display is off. Turned on, it shows usage again."
                ),
            },
            "notice": DONE_NOTICES.get(request.query_params.get("done", "")),
            "action_error": action_error,
        }

    async def _firmware(self, detail: DeviceDetail) -> dict[str, Any]:
        """What the display runs against what the server offers its model, and its standing."""
        offer = FirmwareCoreService().offered(detail.hardware_model)
        state = next(
            (
                d.state
                for d in await self._devices.firmware_states()
                if d.mac_address == detail.mac_address
            ),
            UpdateState.NO_FIRMWARE,
        )
        return {
            "runs": detail.firmware_version or "–",
            "offered": offer.version if offer else "–",
            "standing": UPDATE_STATE_LABELS[state],
            "tone": UPDATE_STATE_TONES[state],
            "auto_update": detail.settings.auto_update,
        }

    async def _playlist_options(self) -> list[dict[str, str]]:
        """The playlists a display can show, the standard screens first (value "")."""
        playlists = await PlaylistCoreService(self.db).list_playlists()
        return [
            {"value": "", "label": STANDARD_SCREENS_NAME},
            *({"value": str(p.id), "label": p.name} for p in playlists),
        ]

    async def _edit_context(
        self,
        request: Request,
        detail: DeviceDetail,
        typed: Mapping[str, str] | None = None,
        errors: list[str] | None = None,
    ) -> dict[str, Any]:
        """A display's edit page (luxwx's display edit: General, Schedule, Device), each field
        filled with what the admin typed (`typed`, after a refused save) or the stored value.
        Every value and option is text, as the form posts it."""
        stored = detail.settings
        values = {
            "name": stored.name or "",
            "time_format": stored.time_format.value,
            "playlist_id": str(stored.playlist_id) if stored.playlist_id else "",
            "brightness_day": str(stored.brightness.day),
            "brightness_night": str(stored.brightness.night),
            "night_start_hour": str(stored.brightness.night_start_hour),
            "night_end_hour": str(stored.brightness.night_end_hour),
            "night_mode": stored.night_mode.value,
            "clock_flip": "1" if stored.clock_flip else "",
            "theme_pack": stored.theme.pack,
            "theme_scheme": stored.theme.scheme.value,
            "auto_update": "1" if stored.auto_update else "",
        }
        # What the page shows, sent back with the form (_unchanged). A refused form keeps the
        # values it was drawn with.
        drawn = {f"{DRAWN}{k}": values[k] for k in SETTINGS_FIELDS}
        if typed is not None:
            values = {
                k: typed.get(k, "" if k in CHECKBOXES else values[k]) for k in values
            }
            drawn = {k: typed[k] for k in drawn if k in typed}
        playlists = await self._playlist_options()
        if values["playlist_id"] not in {p["value"] for p in playlists}:
            # Deleted since the page was drawn: the picker shows, and keeps, the stored one. A
            # choice the admin made of it is said, beside what else the save was refused for.
            if values["playlist_id"] != drawn.get(f"{DRAWN}playlist_id"):
                errors = list(dict.fromkeys([*(errors or []), PLAYLIST_GONE]))
            kept = str(stored.playlist_id) if stored.playlist_id else ""
            values["playlist_id"] = drawn[f"{DRAWN}playlist_id"] = kept
        return {
            **self._links(request),
            **self._device_urls(request, detail.id),
            "device": detail,
            "title": stored.name or detail.mac_address,
            "subtitle": _subtitle(stored.name, detail.hardware_model.value),
            "values": values,
            "drawn": drawn,
            "playlist_options": playlists,
            "playlists_url": str(request.app.url_path_for("admin.playlists")),
            "pack_options": [{"value": p, "label": p.title()} for p in theme_packs()],
            "scheme_options": [
                {"value": s.value, "label": s.value.title()} for s in ThemeScheme
            ],
            "hour_options": [
                {"value": str(h), "label": f"{hour12(h)} · {h:02d}:00"}
                for h in range(24)
            ],
            "clock_options": [
                {"value": f.value, "label": CLOCK_LABELS[f]} for f in TimeFormat
            ],
            "night_options": [
                {"value": m.value, "label": NIGHT_LABELS[m]} for m in NightMode
            ],
            "name_max": NAME_MAX,
            "errors": errors or [],
        }

    async def device_context(
        self, request: Request, device_id: uuid.UUID
    ) -> dict[str, Any]:
        """A display's page; 404 when no device has this id."""
        detail = await self._detail(device_id)
        return self._view_context(request, detail, await self._firmware(detail))

    async def device_edit_context(
        self, request: Request, device_id: uuid.UUID
    ) -> dict[str, Any]:
        """A display's edit page; 404 when no device has this id."""
        return await self._edit_context(request, await self._detail(device_id))

    async def _detail(self, device_id: uuid.UUID) -> DeviceDetail:
        detail = await self._devices.detail(device_id)
        if detail is None:
            raise _no_display()
        return detail

    @staticmethod
    def _read_settings(
        form: Mapping[str, str], errors: list[str]
    ) -> DeviceSettings | None:
        """The edit form as the admin filled it in; None, with `errors`, when it cannot stand."""
        day = _whole(form, "brightness_day", "Day brightness", errors)
        night = _whole(form, "brightness_night", "Night brightness", errors)
        start = _whole(form, "night_start_hour", "Night starts", errors)
        end = _whole(form, "night_end_hour", "Night ends", errors)
        raw_playlist = form.get("playlist_id", "").strip()
        playlist_id: uuid.UUID | None = None
        if raw_playlist:
            try:
                playlist_id = uuid.UUID(raw_playlist)
            except ValueError:
                errors.append("Playlist: pick one from the list")
        raw_night = form.get("night_mode", NightMode.DIM.value)
        if raw_night not in set(NightMode):
            errors.append("At night: pick one from the list")
        if errors:
            return None
        name = form.get("name", "").strip()
        try:
            return DeviceSettings(
                name=name or None,
                playlist_id=playlist_id,
                brightness=Brightness(
                    day=day, night=night, night_start_hour=start, night_end_hour=end
                ),
                theme=Theme(
                    pack=form.get("theme_pack", ""),
                    # Not carried, the stored one is kept (_unchanged).
                    scheme=ThemeScheme(form.get("theme_scheme", ThemeScheme.DARK)),
                ),
                auto_update=bool(form.get("auto_update")),
                time_format=TimeFormat(
                    form.get("time_format", TimeFormat.TWELVE.value)
                ),
                night_mode=NightMode(raw_night),
                clock_flip=bool(form.get("clock_flip")),
            )
        except ValueError as refused:
            errors.extend(refusals(refused, BRIGHTNESS_LABELS))
            return None

    @staticmethod
    def _unchanged(form: Mapping[str, str]) -> list[str]:
        """The SETTINGS_FIELDS a save keeps as they are stored: each the form posts as its page was
        drawn, and each it does not carry. A checkbox it does not carry is unticked."""
        return [
            k
            for k in SETTINGS_FIELDS
            if (k not in form and k not in CHECKBOXES)
            or form.get(k, "") == form.get(DRAWN + k)
        ]

    @staticmethod
    def _done(request: Request, device_id: uuid.UUID, done: str) -> DeviceDone:
        url = request.app.url_path_for("admin.devices.detail", device_id=str(device_id))
        return DeviceDone(location=f"{url}?done={done}")

    async def save_settings(
        self, request: Request, device_id: uuid.UUID, form: FormData
    ) -> DevicePageView | DeviceDone:
        """Store the edit form, then back to the display's page: only what the admin changed on
        it, so a page left open undoes no later save. A refused form shows the edit page again
        with what was wrong (422). 404 when no device has this id."""
        detail = await self._detail(device_id)
        errors: list[str] = []
        typed = _text_fields(form)
        wanted = self._read_settings(typed, errors)
        if wanted is not None:
            try:
                stored = await self._devices.update_settings(
                    device_id, wanted, self._unchanged(typed)
                )
            except ValueError as refused:
                errors.append(str(refused))
            else:
                if not stored:  # deleted since the page was read
                    raise _no_display()
                return self._done(request, device_id, "saved")
        return DevicePageView(
            context=await self._edit_context(request, detail, typed, errors),
            status_code=422,
        )

    async def _action_refused(
        self, request: Request, device_id: uuid.UUID, message: str
    ) -> DevicePageView:
        detail = await self._detail(device_id)
        return DevicePageView(
            context=self._view_context(
                request, detail, await self._firmware(detail), action_error=message
            ),
            status_code=422,
        )

    async def set_enabled(
        self, request: Request, device_id: uuid.UUID, enabled: bool
    ) -> DevicePageView | DeviceDone:
        """Turn the display on or off. 404 when no device has this id."""
        try:
            found = await self._devices.set_enabled(device_id, enabled)
        except DeviceStateError as refused:
            return await self._action_refused(request, device_id, str(refused))
        if not found:
            raise _no_display()
        return self._done(request, device_id, "enabled" if enabled else "disabled")

    async def replace_key(
        self, request: Request, device_id: uuid.UUID, confirmed: bool
    ) -> DevicePageView | DeviceDone:
        """Replace the display's key, once the admin pressed again to confirm. None when no
        device has this id."""
        if not confirmed:
            return await self._action_refused(request, device_id, CONFIRM_ERROR)
        if not await self._devices.replace_key(device_id):
            raise _no_display()
        return self._done(request, device_id, "key")

    async def delete(
        self, request: Request, device_id: uuid.UUID, confirmed: bool
    ) -> DevicePageView | DeviceDone:
        """Delete the display, once the admin pressed again to confirm, then back to the device
        list. 404 when no device has this id."""
        if not confirmed:
            return await self._action_refused(request, device_id, CONFIRM_ERROR)
        if not await self._devices.delete(device_id):
            raise _no_display()
        admin = request.app.url_path_for("admin.index")
        return DeviceDone(location=f"{admin}?deleted=1")
