"""The scripts the operator runs, as documented: the token a machine's Claude Code sends, what
`check` prints, and the app's own scripts as processes."""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import ssl
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from urllib.parse import unquote

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import OtlpSettings, Settings

ROOT = Path(__file__).resolve().parent.parent
TELEMETRY = ROOT / "scripts" / "claude_telemetry.py"
ENDPOINT = "https://luxtokens.example.net/api/v1/otlp"
PLAIN = "t" * 40 + "AB12"


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ct = _load("claude_telemetry_as_run", TELEMETRY)


class _Intake(http.client.HTTPConnection):
    """The intake without a network: http.client builds and checks the real request, and the
    answer is 200 exactly when its Authorization header is `accepts`."""

    accepts = ""
    sent = b""

    def connect(self) -> None:
        return None

    def send(self, data: object) -> None:
        if isinstance(data, bytes):
            self.sent += data

    def getresponse(self) -> object:
        lines = self.sent.decode("latin-1").split("\r\n")
        ok = f"Authorization: {type(self).accepts}" in lines

        class _Answer:
            status = 200 if ok else 401

        return _Answer()


@pytest.fixture
def settings_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "ClaudeCode" / "managed-settings.json"
    monkeypatch.setattr(ct, "managed_path", lambda platform=sys.platform: path)
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ct.http.client, "HTTPSConnection", _Intake)
    return path


# ── a token the exporter cannot send ─────────────────────────────────────────────────────────────


def _exporter_headers(value: str) -> dict[str, str]:
    """OTEL_EXPORTER_OTLP_HEADERS as the OpenTelemetry specification has every exporter read it
    (W3C Baggage: members split at commas, properties after a semicolon dropped, values
    percent-decoded)."""
    out = {}
    for member in value.split(","):
        name, found, rest = member.split(";", 1)[0].partition("=")
        if found:
            out[unquote(name.strip()).lower()] = unquote(rest.strip())
    return out


@pytest.mark.parametrize("token", [PLAIN, "a+/=" * 10], ids=["plain", "base64"])
def test_the_token_set_writes_is_the_token_claude_code_sends(
    token: str, settings_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    OtlpSettings(token=SecretStr(token))  # the server starts with it
    monkeypatch.setattr(_Intake, "accepts", f"Bearer {token}")
    token_file = tmp_path / "token"
    token_file.write_text(token)
    assert (
        ct.main(["set", "--endpoint", ENDPOINT, "--token-file", str(token_file)]) == 0
    )
    env = json.loads(settings_file.read_text())["env"]
    sent = _exporter_headers(env["OTEL_EXPORTER_OTLP_HEADERS"])
    assert sent["authorization"] == f"Bearer {token}"


@pytest.mark.parametrize(
    "token",
    ["k7," + "x" * 40, "k7%41" + "x" * 40, "k7;" + "x" * 40],
    ids=["comma", "percent", "semicolon"],
)
def test_a_token_claude_code_would_send_as_another_is_refused(
    token: str, settings_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By the server at its start, and by `set` before it writes: each says why, and neither
    prints the token."""
    header = _exporter_headers(f"Authorization=Bearer {token}")
    assert header["authorization"] != f"Bearer {token}"
    monkeypatch.setenv("OTLP__TOKEN", token)
    with pytest.raises(ValidationError, match="percent-decoded") as start:
        Settings()
    assert token not in str(start.value)
    monkeypatch.setattr(_Intake, "accepts", f"Bearer {token}")
    token_file = tmp_path / "token"
    token_file.write_text(token)
    with pytest.raises(SystemExit, match="percent-decoded") as refused:
        ct.main(["set", "--endpoint", ENDPOINT, "--token-file", str(token_file)])
    assert token not in str(refused.value)
    assert not settings_file.exists()


# ── check must not print the token ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "tail", [pytest.param("", id="control"), pytest.param("\n", id="newline")]
)
def test_check_never_prints_the_token(
    tail: str, tmp_path: Path, settings_file: Path
) -> None:
    """A settings file written by hand from a token file keeps the file's last newline; `check`
    is run as its own process, and what reaches the terminal is read whole."""
    settings_file.parent.mkdir()
    settings_file.write_text(json.dumps({"env": ct.intake_env(PLAIN + tail, ENDPOINT)}))
    runner = tmp_path / "runner.py"
    runner.write_text(
        "import importlib.util, pathlib, sys\n"
        f"spec = importlib.util.spec_from_file_location('ct', {str(TELEMETRY)!r})\n"
        "ct = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(ct)\n"
        f"ct.managed_path = lambda *a: pathlib.Path({str(settings_file)!r})\n"
        "ct.http.client.HTTPSConnection.connect = lambda self: (_ for _ in ()).throw(OSError('no network'))\n"
        "sys.exit(ct.main(['check']))\n"
    )
    done = subprocess.run(
        [sys.executable, str(runner)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    printed = done.stdout + done.stderr
    assert "endpoint" in printed
    assert PLAIN not in printed, printed[-600:]


def test_a_refused_certificate_is_said_as_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ssl.SSLCertVerificationError is an OSError and a ValueError: no fault of the header."""

    def refused(self: http.client.HTTPConnection) -> None:
        raise ssl.SSLCertVerificationError("self-signed certificate")

    monkeypatch.setattr(ct.http.client.HTTPSConnection, "connect", refused)
    said = ct.post_status(f"{ENDPOINT}/v1/logs", f"Authorization=Bearer {PLAIN}")
    assert said.startswith("unreachable") and "self-signed certificate" in said


# ── check on a folder this user cannot enter ─────────────────────────────────────────────────────


@pytest.mark.parametrize("closed", ["file", "folder"], ids=["control-file", "folder"])
def test_check_says_when_the_file_is_not_readable(
    closed: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The script's own message: "it or its folder is not readable by this user"."""
    assert os.getuid() != 0, "root reads everything: this needs an ordinary user"
    folder = tmp_path / "ClaudeCode"
    folder.mkdir()
    path = folder / "managed-settings.json"
    path.write_text(json.dumps({"env": ct.intake_env(PLAIN, ENDPOINT)}))
    (path if closed == "file" else folder).chmod(0o000)
    try:
        code = ct.cmd_check(path)
    finally:
        folder.chmod(0o700)
    printed = capsys.readouterr().out
    assert code == 1
    assert "not readable by this user" in printed, printed


# ── the app's scripts, each as its own process ───────────────────────────────────────────────────


def _script(*args: str, stdin: bytes = b"", **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", *args],
        input=stdin,
        capture_output=True,
        timeout=60,
        check=False,
        env={**os.environ, **env},
    )


def test_control_export_sql_prints_one_statement_and_nothing_else() -> None:
    done = _script(
        "app.scripts.dev_sync", "export-sql", "--table", "claude_event", "--days", "29"
    )
    assert done.returncode == 0, done.stderr[-2000:]
    out = done.stdout.decode()
    assert out.startswith("COPY (SELECT ") and out.count("\n") > 0
    assert out.rstrip().endswith("TO STDOUT (FORMAT binary);")


def test_control_import_refuses_production_before_reading() -> None:
    done = _script(
        "app.scripts.dev_sync",
        "import",
        "--table",
        "claude_event",
        "--days",
        "1",
        stdin=b"junk",
        ENVIRONMENT="production",
    )
    assert done.returncode == 2
    assert b"REFUSING" in done.stderr


def test_an_empty_stream_is_a_failed_import_not_a_success() -> None:
    """prod's psql failing before its first byte leaves the import an empty stdin."""
    done = _script(
        "app.scripts.dev_sync",
        "import",
        "--table",
        "claude_metric",
        "--days",
        "1",
        ENVIRONMENT="dev",
    )
    assert done.returncode != 0, done.stderr[-2000:]


def test_control_device_crashes_prints_json_alone() -> None:
    done = _script("app.scripts.device_crashes")
    assert done.returncode == 0, done.stderr[-2000:]
    assert isinstance(json.loads(done.stdout), list)
