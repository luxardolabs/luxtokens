"""A startup with a broken environment refuses without printing the InfluxDB token, and a token
with no INFLUX__URL refuses to start: no default points at any server. Each case has a control."""

import base64

import pytest
from pydantic import ValidationError

from app.core.config import Settings

# Token-shaped (88 base64 characters, as an InfluxDB token is), built here so no secret-like
# literal is committed.
TOKEN = base64.b64encode(bytes(range(64))).decode()
PIECE = 6  # a token piece this long in an error is a leak


def _leaked(text: str) -> list[str]:
    return [
        TOKEN[i : i + PIECE]
        for i in range(len(TOKEN) - PIECE + 1)
        if TOKEN[i : i + PIECE] in text
    ]


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for key in ("ALLOWED_HOSTS", "INFLUX__URL", "INFLUX__TOKEN", "DEFAULT_TIMEZONE"):
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize(
    "values",
    [
        {"INFLUX__URL": "http://influx.invalid:8086", "INFLUX__TOKEN": TOKEN},
        {"INFLUX__TOKEN": TOKEN},
        {
            "INFLUX__URL": "http://influx.invalid:8086",
            "INFLUX__TOKEN": TOKEN,
            "DEFAULT_TIMEZONE": "Mars/Olympus",
        },
    ],
    ids=["allowed-hosts-missing", "only-the-token-set", "two-errors"],
)
def test_a_refused_start_never_prints_the_token(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, str]
) -> None:
    _env(monkeypatch, **values)
    with pytest.raises(ValidationError) as refused:
        Settings()
    text = str(refused.value)
    assert "Field required" in text  # the refusal still names what is wrong
    assert not _leaked(text), _leaked(text)


def test_control_a_good_environment_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(
        monkeypatch,
        ALLOWED_HOSTS="localhost",
        INFLUX__URL="http://influx.invalid:8086",
        INFLUX__TOKEN=TOKEN,
    )
    s = Settings()
    assert s.influx.token.get_secret_value() == TOKEN
    assert TOKEN not in repr(s)


def test_an_environment_naming_the_claude_bucket_still_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An environment file written when InfluxDB held Claude data still sets INFLUX__BUCKET; it is
    no setting now, and the app starts with it and reads bucket `system` only."""
    _env(
        monkeypatch,
        ALLOWED_HOSTS="localhost",
        INFLUX__URL="http://influx.invalid:8086",
        INFLUX__TOKEN=TOKEN,
        INFLUX__BUCKET="claude",
    )
    s = Settings()
    assert s.influx.system_bucket == "system"
    assert "claude" not in s.influx.model_dump().values()


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "influx.example.net:8086",
        "ftp://influx.example.net",
        "http://",
        "http://influx.example.net:80x6",
        "http://influx.example.net:8086:8086",
        "http://influx.example.net:80860",
        "http://influx.example.net :8086",
        "http://reader:Zq9secretPW@influx.example.net:8086",
        "http://reader@influx.example.net:8086",
        "http://influx.example.net:8086/?org=example-org",
        "http://influx.example.net:8086/#influx",
        "http://influx.example.net:0",
    ],
    ids=[
        "empty",
        "blank",
        "no-scheme",
        "not-http",
        "no-host",
        "port-typo",
        "port-twice",
        "port-out-of-range",
        "space-in-host",
        "user-and-password",
        "user",
        "query",
        "fragment",
        "port-zero",
    ],
)
def test_an_unusable_influx_url_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    _env(monkeypatch, ALLOWED_HOSTS="localhost", INFLUX__URL=url, INFLUX__TOKEN=TOKEN)
    with pytest.raises(ValidationError) as refused:
        Settings()
    assert "influx.url" in str(refused.value)
    assert not _leaked(str(refused.value))
    assert "Zq9secretPW" not in str(refused.value)


def test_a_refused_url_never_prints_its_userinfo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "Zq9secretPW"
    _env(
        monkeypatch,
        ALLOWED_HOSTS="localhost",
        INFLUX__URL=f"http://reader:{secret}＃@influx.example.net:80860",
        INFLUX__TOKEN=TOKEN,
    )
    with pytest.raises(ValidationError) as refused:
        Settings()
    assert secret not in str(refused.value)


@pytest.mark.parametrize(
    ("url", "base"),
    [
        (
            "http://influx.example.net:8086",
            "http://influx.example.net:8086",
        ),
        (" https://influx.example:443 ", "https://influx.example"),
        ("http://influx.example/prefix/", "http://influx.example/prefix"),
        # No port: the default for the scheme, as any URL (an InfluxDB behind a proxy on 80/443).
        ("http://influx.example.net", "http://influx.example.net"),
        ("https://influx.example", "https://influx.example"),
    ],
)
def test_control_a_usable_influx_url_starts(
    monkeypatch: pytest.MonkeyPatch, url: str, base: str
) -> None:
    _env(monkeypatch, ALLOWED_HOSTS="localhost", INFLUX__URL=url, INFLUX__TOKEN=TOKEN)
    assert Settings().influx.base_url == base


@pytest.mark.parametrize(
    "suffix", ["\r", "\n", " ", "\t", "\x1b"], ids=["cr", "lf", "space", "tab", "esc"]
)
def test_a_token_the_client_cannot_send_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    _env(
        monkeypatch,
        ALLOWED_HOSTS="localhost",
        INFLUX__URL="http://influx.invalid:8086",
        INFLUX__TOKEN=TOKEN + suffix,
    )
    with pytest.raises(ValidationError) as refused:
        Settings()
    assert "INFLUX__TOKEN holds whitespace or a control character" in str(refused.value)
    assert not _leaked(str(refused.value))


def test_a_missing_influx_url_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, ALLOWED_HOSTS="localhost", INFLUX__TOKEN=TOKEN)
    with pytest.raises(ValidationError) as refused:
        Settings()
    assert "influx.url" in str(refused.value)
