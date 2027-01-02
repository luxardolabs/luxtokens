"""Application settings, read from the environment (nested keys use `__`, e.g. INFLUX__TOKEN)."""

from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from limits import parse_many
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    HttpUrl,
    SecretStr,
    field_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.core.session_secret import SecretKey
from app.core.trusted_host import AllowedHosts


def _comma_list(value: object) -> object:
    """`a.example.com,b.example.com` -> ["a.example.com", "b.example.com"]; blanks and
    repeats dropped."""
    if isinstance(value, str):
        return list(dict.fromkeys(p.strip() for p in value.split(",") if p.strip()))
    return value


# A comma-separated env value (NoDecode: never read as JSON).
CommaList = Annotated[list[str], NoDecode, BeforeValidator(_comma_list)]


class InfluxSettings(BaseModel):
    """The read-only InfluxDB source: bucket `system` (Telegraf's host metrics). Optional as a
    whole (`Settings.influx`): set, the URL and the token are both required."""

    # An http(s) URL with a host, and a valid port when it names one (a URL without one uses 80
    # for http and 443 for https, as any URL does; InfluxDB's own port, 8086, is written out). A
    # process with INFLUX__TOKEN and no INFLUX__URL, or a URL the client cannot use, refuses to
    # start: it never reads a server by default.
    url: HttpUrl
    # The InfluxDB organisation the bucket is in; required with the URL.
    org: str = Field(min_length=1)
    # Telegraf host metrics (cpu, mem) for the hosts in METRIC_HOSTS.
    system_bucket: str = Field(default="system")
    # A READ-ONLY token for bucket `system`. Never an admin token; never logged or
    # rendered. An empty one refuses to start, as a missing one does.
    token: SecretStr = Field(min_length=1)
    timeout_ms: int = Field(default=10_000, ge=1_000)

    @field_validator("token")
    @classmethod
    def _sendable_token(cls, token: SecretStr) -> SecretStr:
        """A token the client can send in its Authorization header: no whitespace or control
        character (a token file saved with CRLF ends in one), or the process refuses to start."""
        if any(c.isspace() or not c.isprintable() for c in token.get_secret_value()):
            raise ValueError(
                "INFLUX__TOKEN holds whitespace or a control character "
                "(a token file with CRLF line endings?)"
            )
        return token

    @field_validator("url")
    @classmethod
    def _client_can_use(cls, url: HttpUrl) -> HttpUrl:
        """A URL the client can be given as is: no user or password (the client authenticates
        with the token, and aiohttp refuses both together on every request), and no query or
        fragment (the client appends its paths after the whole URL)."""
        if url.username is not None or url.password is not None:
            raise ValueError(
                "INFLUX__URL must not carry a user or password: use INFLUX__TOKEN"
            )
        if url.query is not None or url.fragment is not None:
            raise ValueError("INFLUX__URL must not carry a query string or fragment")
        if url.port == 0:
            raise ValueError("INFLUX__URL must name a port other than 0")
        return url

    @property
    def base_url(self) -> str:
        """The URL the client is given, without the trailing slash HttpUrl adds to a URL with no
        path (`http://host:8086` is written `http://host:8086/`): the client appends
        `/api/v2/...` to what it is given."""
        return str(self.url).rstrip("/")


class DatabaseSettings(BaseModel):
    """The TimescaleDB store Claude Code's OTLP lands in (DATABASE__URL and its pool)."""

    # Required, with no default: a process with no DATABASE__URL refuses to start, so it never
    # writes to a database it was not given. The async driver: postgresql+asyncpg://…
    url: SecretStr
    pool_size: int = Field(default=5, ge=1, le=50)
    max_overflow: int = Field(default=5, ge=0, le=50)
    pool_timeout: int = Field(default=30, ge=1)
    # Recycle a pooled connection after this many seconds, so one the network dropped is replaced.
    pool_recycle: int = Field(default=300, ge=30)
    # Seconds one statement may run before the driver cancels it.
    command_timeout: int = Field(default=60, ge=1)
    application_name: str = Field(default="luxtokens")

    @field_validator("url")
    @classmethod
    def _async_driver(cls, url: SecretStr) -> SecretStr:
        """The engine is async: a URL for any other driver refuses at startup, not at first use."""
        if not url.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE__URL must start with postgresql+asyncpg://")
        return url

    @field_validator("url")
    @classmethod
    def _one_reading(cls, url: SecretStr) -> SecretStr:
        """A URL that reads one way: a raw @ in the password would move the rest of the password
        into the host's place, and a failed connection names its host in the log. No message
        here, and none it hides, quotes the URL."""
        value = url.get_secret_value()
        if value.count("@") > 1:
            raise ValueError(
                "DATABASE__URL holds more than one @: only the one before the host is "
                "written as @, any other (user name, password, options) as %40"
            )
        try:
            make_url(value)
        except ArgumentError, ValueError:
            raise ValueError(
                "DATABASE__URL is not a database URL: "
                "postgresql+asyncpg://<user>:<password>@<host>:<port>/<database>"
            ) from None
        return url


class OtlpSettings(BaseModel):
    """The OTLP/HTTP intake Claude Code sends its metrics and events to."""

    # The bearer token every machine's Claude Code sends (OTEL_EXPORTER_OTLP_HEADERS=
    # "Authorization=Bearer <token>"). Required: the intake never accepts an unauthenticated write.
    token: SecretStr
    # The largest request body accepted, compressed or not, and the largest it may inflate to.
    max_body_bytes: int = Field(default=4 * 1024 * 1024, ge=64 * 1024)
    # Token checks per client address (every export counts, accepted or refused). Claude Code sends
    # metrics every minute and events every few seconds per session, so a host running many
    # sessions stays well under it; a client guessing the token does not.
    rate_limit: str = Field(default="1200/minute")

    @field_validator("rate_limit")
    @classmethod
    def _readable_rate(cls, value: str) -> str:
        """A rate the limiter can count: one it cannot read would leave the token's guesses
        unlimited, and one of 0 would refuse every export."""
        try:
            rates = parse_many(value)
        except ValueError:
            rates = []
        if not rates or any(r.amount < 1 for r in rates):
            raise ValueError(
                f"OTLP__RATE_LIMIT {value!r} is not a rate: write a number and a period, such as"
                " 1200/minute"
            )
        return value

    @field_validator("token")
    @classmethod
    def _strong_token(cls, token: SecretStr) -> SecretStr:
        """At least 32 printable characters with no whitespace: a header value every exporter can
        send, and long enough that guessing it is not a way in. None of them a comma, a semicolon
        or a percent sign, which the setting Claude Code sends it from gives a meaning."""
        value = token.get_secret_value()
        if len(value) < 32 or any(c.isspace() or not c.isprintable() for c in value):
            raise ValueError(
                "OTLP__TOKEN must be at least 32 printable characters with no whitespace"
            )
        if any(c in ",;%" for c in value):
            raise ValueError(
                "OTLP__TOKEN must hold no comma, semicolon or percent sign: Claude Code reads "
                "OTEL_EXPORTER_OTLP_HEADERS as a comma-separated, percent-decoded list, and "
                "would send another token"
            )
        return token


class ThresholdSettings(BaseModel):
    """Where Today and Insights turn a figure red (THRESHOLDS__<NAME>, e.g. THRESHOLDS__HOOK_RUN_S).
    What costs real time or fails is worth a look: a hook run often whose slow run takes seconds
    (a slow hook run a few times costs minutes, and is not flagged), a run past half a minute,
    connections or tool runs failing more than one time in twenty, and rate limits or errors
    from Claude many times a day (one now and then is Claude Code's own retry at work)."""

    # A hook whose slow run (p90) takes longer than this, over at least `hook_min_runs` runs.
    hook_p90_s: float = Field(default=3.0, gt=0)
    hook_min_runs: int = Field(default=100, ge=1)
    # A single hook run longer than this.
    hook_run_s: float = Field(default=30.0, gt=0)
    # More than this share of MCP connection tries failed.
    mcp_failure_percent: float = Field(default=5.0, ge=0, le=100)
    # More than this share of a tool's runs failed (with at least `tool_min_runs` runs).
    tool_failure_percent: float = Field(default=5.0, ge=0, le=100)
    tool_min_runs: int = Field(default=20, ge=1)
    # At least this many rate-limited requests a day of the span, or other errors from Claude.
    rate_limits_per_day: int = Field(default=20, ge=1)
    errors_per_day: int = Field(default=5, ge=1)


class Settings(BaseSettings):
    """Process settings."""

    # hide_input_in_errors: a startup error (a required key missing) would otherwise print every
    # setting it was given, INFLUX__TOKEN among them. Nested models report through this config.
    model_config = SettingsConfigDict(
        env_nested_delimiter="__", extra="ignore", hide_input_in_errors=True
    )

    environment: str = Field(default="production")
    build_version: str = Field(default="dev")
    build_commit: str = Field(default="unknown")
    # When the image was built (ISO 8601 UTC, the image's BUILD_TIMESTAMP); the gear menu shows it.
    build_timestamp: str = Field(default="unknown")
    # The business/display zone: spend windows (today, this week, this month) are its calendar
    # boundaries, and every displayed time is converted to it at the template edge.
    default_timezone: str = Field(default="America/Chicago")
    # Hosts the app answers for (ALLOWED_HOSTS, comma-separated, per environment). Required.
    allowed_hosts: AllowedHosts
    # Hosts whose CPU and memory the page graphs (METRIC_HOSTS, comma-separated Telegraf `host`s),
    # in this order; none by default. Today draws the pinned ones, the Servers page every one.
    metric_hosts: CommaList = Field(default_factory=list)
    # The firmware the server offers its displays: <FIRMWARE_DIR>/<model>/<version>/
    # firmware.ota.bin, firmware.factory.bin and version.txt. The image ships the release's
    # (the pinned luxtokens-firmware image, `make publish-artifact`).
    firmware_dir: str = Field(default="/app/firmware")
    # The hosts' CPU and memory (INFLUX__*). Unset, the app reads no InfluxDB and draws no hosts.
    influx: InfluxSettings | None = None
    database: DatabaseSettings
    otlp: OtlpSettings
    thresholds: ThresholdSettings = ThresholdSettings()
    # The app's name (APP_NAME, which the image sets): the session layer binds its signing key to it.
    APP_NAME: str = Field(min_length=1)
    # The session layer's signing key (app/core/session_secret.py): required, from the environment.
    SECRET_KEY: SecretKey

    @property
    def servers_shown(self) -> bool:
        """There are servers to show: an InfluxDB to read them from, and at least one named."""
        return self.influx is not None and bool(self.metric_hosts)

    @property
    def dev_pages_shown(self) -> bool:
        """The developer pages (the component catalogue) exist here: anywhere but production."""
        return self.environment != "production"

    @field_validator("default_timezone")
    @classmethod
    def _zone_exists(cls, value: str) -> str:
        """Refuse a zone name the tz database does not know, at startup rather than at render, the
        four that PostgreSQL reads as a fixed offset while Python gives them a summer time (the
        store's days would not be the pages'), and `localtime`, a file of this machine that
        PostgreSQL does not know."""
        if value.upper() in ("CET", "EET", "MET", "WET"):
            raise ValueError(
                f"DEFAULT_TIMEZONE {value!r} is an abbreviation the database reads without"
                " summer time: name a city, such as Europe/Berlin"
            )
        if value == "localtime":
            raise ValueError(
                "DEFAULT_TIMEZONE 'localtime' is no zone the database knows: name a city, such"
                " as Europe/Berlin"
            )
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as e:
            raise ValueError(
                f"DEFAULT_TIMEZONE {value!r} is not a known IANA zone"
            ) from e
        return value


settings = Settings()
