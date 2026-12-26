"""scripts/claude_telemetry.py: the one command that points a machine's Claude Code at luxtokens."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "claude_telemetry.py"
TOKEN = "t" * 40 + "AB12"
ENDPOINT = "https://luxtokens.example.net/api/v1/otlp"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("claude_telemetry", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ct = _load()


@pytest.fixture
def settings_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "ClaudeCode" / "managed-settings.json"
    monkeypatch.setattr(ct, "managed_path", lambda platform=sys.platform: path)
    return path


def _ok(endpoint: str, header: str) -> dict[str, str]:
    return {"metrics": "200", "logs": "200"}


def test_managed_path_is_the_file_claude_code_obeys_on_each_platform() -> None:
    assert ct.managed_path("darwin") == Path(
        "/Library/Application Support/ClaudeCode/managed-settings.json"
    )
    assert ct.managed_path("linux") == Path("/etc/claude-code/managed-settings.json")
    with pytest.raises(SystemExit):
        ct.managed_path("win32")


def test_merged_replaces_every_otel_key_and_keeps_the_rest() -> None:
    old = {
        "includeCoAuthoredBy": False,
        "env": {
            "OTEL_EXPORTER_OTLP_ENDPOINT": "http://influx.example.net:4317",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "grpc",
            "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": "http://elsewhere:4318",
            "DISABLE_AUTOUPDATER": "1",
        },
    }
    new = ct.merged(old, TOKEN, ENDPOINT)
    assert new["includeCoAuthoredBy"] is False
    assert new["env"] == {"DISABLE_AUTOUPDATER": "1", **ct.intake_env(TOKEN, ENDPOINT)}
    assert new["env"]["OTEL_EXPORTER_OTLP_HEADERS"] == f"Authorization=Bearer {TOKEN}"
    assert "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT" not in new["env"]


def test_merged_refuses_an_env_that_is_not_an_object() -> None:
    with pytest.raises(SystemExit):
        ct.merged({"env": ["OTEL_X=1"]}, TOKEN, ENDPOINT)


def test_set_keeps_the_files_mode_and_backs_up_the_old_one(
    settings_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text(
        json.dumps({"env": {"OTEL_EXPORTER_OTLP_PROTOCOL": "grpc"}})
    )
    settings_file.chmod(0o600)
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ct, "probe", _ok)
    monkeypatch.setattr(ct.getpass, "getpass", lambda prompt="": TOKEN)

    assert ct.main(["set", "--endpoint", ENDPOINT]) == 0

    assert json.loads(settings_file.read_text())["env"] == ct.intake_env(
        TOKEN, ENDPOINT
    )
    assert settings_file.stat().st_mode & 0o777 == 0o600
    (backup,) = settings_file.parent.glob("managed-settings.json.bak-*")
    assert json.loads(backup.read_text()) == {
        "env": {"OTEL_EXPORTER_OTLP_PROTOCOL": "grpc"}
    }
    assert backup.stat().st_mode & 0o777 == 0o600
    assert TOKEN not in capsys.readouterr().out


def test_set_creates_the_file_where_there_is_none_and_leaves_the_token_file(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_file = settings_file.parent.parent / "token"
    token_file.write_text(TOKEN + "\n")
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ct, "probe", _ok)

    assert (
        ct.main(["set", "--endpoint", ENDPOINT, "--token-file", str(token_file)]) == 0
    )
    assert json.loads(settings_file.read_text()) == {
        "otelHeadersHelper": "",
        "env": ct.intake_env(TOKEN, ENDPOINT),
    }
    assert token_file.exists()


def test_set_changes_nothing_when_the_intake_refuses_the_token(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text('{"env": {}}')
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ct, "probe", lambda e, h: {"metrics": "401", "logs": "401"})
    monkeypatch.setattr(ct.getpass, "getpass", lambda prompt="": TOKEN)

    assert ct.main(["set", "--endpoint", ENDPOINT]) == 1
    assert settings_file.read_text() == '{"env": {}}'
    assert list(settings_file.parent.glob("*.bak-*")) == []


def test_set_without_root_asks_for_sudo_and_changes_nothing(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ct.os, "geteuid", lambda: 1000)
    assert ct.main(["set", "--endpoint", ENDPOINT]) == 2
    assert not settings_file.exists()


def test_check_passes_on_the_settings_set_writes(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ct, "probe", _ok)
    ct.write_settings(settings_file, ct.merged({}, TOKEN, ENDPOINT))
    assert ct.main(["check"]) == 0


@pytest.mark.parametrize(
    "env",
    [
        {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://influx.example.net:4317"},
        {"OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": "http://elsewhere:4318"},
    ],
)
def test_check_fails_on_settings_that_send_elsewhere(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    monkeypatch.setattr(ct, "probe", _ok)
    ct.write_settings(settings_file, {"env": {**ct.intake_env(TOKEN, ENDPOINT), **env}})
    assert ct.main(["check", "--endpoint", ENDPOINT]) == 1


def test_check_passes_on_a_root_only_file(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ct, "probe", _ok)
    ct.write_settings(settings_file, ct.merged({}, TOKEN, ENDPOINT))
    settings_file.chmod(0o600)
    assert ct.main(["check"]) == 0


def test_header_token_reads_only_a_bearer_authorization() -> None:
    assert ct.header_token(f"Authorization=Bearer {TOKEN}") == TOKEN
    assert ct.header_token(f"X-Key={TOKEN}") == ""


def test_set_needs_the_intake_it_points_at(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    with pytest.raises(SystemExit) as refused:
        ct.main(["set"])
    assert refused.value.code == 2


def test_set_writes_and_tests_the_intake_it_is_given(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probed: list[str] = []
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ct, "probe", lambda e, h: probed.append(e) or _ok(e, h))
    monkeypatch.setattr(ct.getpass, "getpass", lambda prompt="": TOKEN)
    other = "https://usage.example.org/api/v1/otlp"
    assert ct.main(["set", "--endpoint", other]) == 0
    env = json.loads(settings_file.read_text())["env"]
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == other
    assert probed == [other]


def test_check_with_an_endpoint_fails_on_a_file_naming_another(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ct, "probe", _ok)
    ct.write_settings(settings_file, ct.merged({}, TOKEN, ENDPOINT))
    assert ct.main(["check", "--endpoint", ENDPOINT]) == 0
    assert (
        ct.main(["check", "--endpoint", "https://other.example.org/api/v1/otlp"]) == 1
    )
