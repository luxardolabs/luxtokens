"""Closed-set values, typed at every layer (ADR-001)."""

from datetime import timedelta
from enum import StrEnum


class BreakdownDimension(StrEnum):
    """What today's spend is broken down by: each value names one metric tag."""

    REPO = "repo"
    HOST = "host"
    MODEL = "model"
    SKILL = "skill"
    MCP = "mcp"
    EFFORT = "effort"
    USER = "user"


class HistoryDimension(StrEnum):
    """A metric tag the history can be filtered and split by. The order is the order of a day
    fact's tag values (`DayFact.tags`)."""

    REPO = "repo"
    HOST = "host"
    MODEL = "model"
    SKILL = "skill"
    MCP = "mcp"
    EFFORT = "effort"
    SOURCE = "source"
    USER = "user"


class RangePreset(StrEnum):
    """The span of days a history page shows: the last N days to today, this month so far,
    last month, every day with data, or the days the viewer picked (`from`, `to`)."""

    D7 = "7d"
    D30 = "30d"
    D90 = "90d"
    MTD = "mtd"
    LAST_MONTH = "last-month"
    ALL = "all"
    CUSTOM = "custom"


class TrendMeasure(StrEnum):
    """What the daily chart draws: spend by model family, tokens by type, or sessions."""

    USD = "usd"
    TOKENS = "tokens"
    SESSIONS = "sessions"


class TrendGroup(StrEnum):
    """What one bar of the Trends chart covers: a day, a week (Monday first) or a calendar
    month."""

    DAY = "day"
    WEEK = "week"
    MONTH = "month"


class StackBy(StrEnum):
    """What a bar is split by: the measure's own parts (spend by model family, tokens by type),
    or the model, repo, host or user it came from."""

    PARTS = "parts"
    MODEL = "model"
    REPO = "repo"
    HOST = "host"
    USER = "user"


class BreakdownSort(StrEnum):
    """What the breakdowns table is ordered by: a figure (the largest first), the change in
    spend against the period before (the largest rise first), or the name."""

    USD = "usd"
    CHANGE = "change"
    TOKENS = "tokens"
    SESSIONS = "sessions"
    REQUESTS = "requests"
    LINES = "lines"
    COMMITS = "commits"
    NAME = "name"


class Page(StrEnum):
    """A page in the top bar's navigation."""

    TODAY = "today"
    TRENDS = "trends"
    BREAKDOWNS = "breakdowns"
    REPORT = "report"
    INSIGHTS = "insights"
    ADMIN = "admin"


class ErrorKind(StrEnum):
    """The errors Claude Code reports as events: an API error, a refused request, and an error of
    its own."""

    API_ERROR = "api_error"
    API_REFUSAL = "api_refusal"
    INTERNAL_ERROR = "internal_error"


class AlertTone(StrEnum):
    """How a threshold alert reads (docs/DESIGN.md §3): something to look at (the pack's accent,
    the app's amber), or something failing (its warn, red)."""

    LOOK = "look"
    FAILING = "failing"


class InsightRange(StrEnum):
    """How far back the insights page reaches: today (the display zone's day so far, the span
    Today's alerts count), a day, a week or a month (the raw events are kept 30 days)."""

    TODAY = "today"
    DAY = "24h"
    WEEK = "7d"
    MONTH = "30d"


class Coverage(StrEnum):
    """How much of a period the data reaches: none of it (the period ends before the first
    day with data), part (it starts before), or all."""

    NONE = "none"
    PARTIAL = "partial"
    FULL = "full"


class HostSpan(StrEnum):
    """How far back the host CPU and memory charts reach: each value is its own label."""

    H1 = "1h"
    H3 = "3h"
    H6 = "6h"
    H12 = "12h"
    H24 = "24h"

    @property
    def span(self) -> timedelta:
        """The chart's reach back from now."""
        return timedelta(hours=int(self.value.removesuffix("h")))

    @property
    def every(self) -> timedelta:
        """The bucket each chart point is the mean of: the span in 72 buckets, rounded to whole
        minutes (1h: 1 min, 3h: 2 min, 6h: 5 min, 12h: 10 min, 24h: 20 min)."""
        return timedelta(minutes=max(1, round(self.span / timedelta(minutes=1) / 72)))


class HostSort(StrEnum):
    """The order of the host charts: by name, or the busiest first by the latest CPU or memory
    in use."""

    NAME = "name"
    CPU = "cpu"
    MEM = "mem"


class ServerSort(StrEnum):
    """The order of the Servers page: by name, or the most first by the latest CPU or memory in
    use, by today's spend, or by when it last reported."""

    NAME = "name"
    CPU = "cpu"
    MEM = "mem"
    SPEND = "spend"
    SEEN = "seen"


class HostBand(StrEnum):
    """One coloured band of a host chart: the CPU split by where its time went, memory by what
    holds it. Each value is the band's label and CSS class suffix (`b-<value>`)."""

    USER = "user"
    SYSTEM = "system"
    IOWAIT = "iowait"
    USED = "used"
    CACHE = "cache"


class DetailView(StrEnum):
    """Which of today's detail tables the panel shows under its toggle."""

    CACHE = "cache"
    LATENCY = "latency"
    TOOLS = "tools"
    CODE = "code"


class OtlpEncoding(StrEnum):
    """How an OTLP/HTTP export request is encoded (its Content-Type), and its answer with it."""

    PROTOBUF = "application/x-protobuf"
    JSON = "application/json"


class UpdateState(StrEnum):
    """Where a display stands against the firmware the server offers for its model."""

    CURRENT = "current"
    OFFERED = "offered"
    AUTO_UPDATE_OFF = "auto_update_off"
    NEEDS_USB_FLASH = "needs_usb_flash"
    NOT_ACTIVE = "not_active"
    NO_FIRMWARE = "no_firmware"


class DeviceStatus(StrEnum):
    """Where a desk display is in its life: registered and showing its claim code, claimed by an
    admin and showing usage, or turned off by an admin."""

    UNCLAIMED = "unclaimed"
    ACTIVE = "active"
    DISABLED = "disabled"


class HardwareModel(StrEnum):
    """The desk displays the device API serves, and the chip family ESP Web Tools flashes."""

    D1001 = "d1001"


class DevicePage(StrEnum):
    """The pages a desk display swipes between, each reading its own usage route."""

    OVERVIEW = "overview"
    SESSIONS = "sessions"
    REQUESTS = "requests"
    BREAKDOWN = "breakdown"
    HOSTS = "hosts"
    TODAY = "today"
    TRENDS = "trends"
    # Big-card pages, given to a device by choice (not in the default list).
    SPARK = "spark"
    NOW = "now"
    MONTH = "month"
    # The last day's hooks, tools, subagent types, skills and compactions, given by choice.
    INSIGHTS = "insights"
    # The time and date, large, with today's and this month's spend beneath: it reads nothing of
    # its own (the display's clock, and the overview read it already makes).
    CLOCK = "clock"


class ResetReason(StrEnum):
    """Why a display last restarted, as ESP-IDF's esp_reset_reason() names it."""

    POWER_ON = "power_on"
    EXTERNAL = "external"
    SOFTWARE = "software"
    PANIC = "panic"
    INTERRUPT_WATCHDOG = "interrupt_watchdog"
    TASK_WATCHDOG = "task_watchdog"
    OTHER_WATCHDOG = "other_watchdog"
    DEEP_SLEEP = "deep_sleep"
    BROWNOUT = "brownout"
    SDIO = "sdio"
    USB = "usb"
    JTAG = "jtag"
    EFUSE = "efuse"
    POWER_GLITCH = "power_glitch"
    CPU_LOCKUP = "cpu_lockup"
    UNKNOWN = "unknown"


class ThemeScheme(StrEnum):
    """A theme pack's two schemes."""

    DARK = "dark"
    LIGHT = "light"


class NightMode(StrEnum):
    """What a desk display does in its night hours: dims to the night level (the default), turns
    its screen off (a touch lights it for 30 s), or shows only the clock at the night level,
    drawn in the theme's colors or in one dim red."""

    DIM = "dim"
    OFF = "off"
    CLOCK = "clock"
    RED_CLOCK = "red_clock"


class TimeFormat(StrEnum):
    """How a desk display writes a time of day: 12-hour with AM/PM (the default), or 24-hour."""

    TWELVE = "12h"
    TWENTY_FOUR = "24h"


class StoreJob(StrEnum):
    """A TimescaleDB policy job of the store (its proc_name): compressing a hypertable's old
    chunks, dropping raw events past 30 days, refreshing the events' daily rollup."""

    COMPRESSION = "policy_compression"
    RETENTION = "policy_retention"
    REFRESH = "policy_refresh_continuous_aggregate"


class JobRunStatus(StrEnum):
    """How a TimescaleDB job's last run ended (its job_stats.last_run_status)."""

    SUCCESS = "Success"
    FAILED = "Failed"


class ImageType(StrEnum):
    """The media type of a picture in the guides."""

    PNG = "image/png"
    WEBP = "image/webp"
