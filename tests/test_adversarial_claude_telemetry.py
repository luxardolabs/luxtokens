"""Adversarial: scripts/claude_telemetry.py and the Makefile's claude-telemetry recipe, attacked."""

from __future__ import annotations

import ast
import http.client
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "claude_telemetry.py"
TOKEN = "t" * 40 + "AB12"
ENDPOINT = "https://luxtokens.example.net/api/v1/otlp"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("claude_telemetry_adv", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ct = _load()


def _ok(endpoint: str, header: str) -> dict[str, str]:
    return {"metrics": "200", "logs": "200"}


@pytest.fixture
def as_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ct, "probe", _ok)
    monkeypatch.setattr(ct.getpass, "getpass", lambda prompt="": TOKEN)


# --- 1. An interrupted remote sudo step leaves no token on the host --------------------------


def _remote_command(d: str) -> str:
    """The command `ssh -t HOST "..."` runs on the remote, as make and the local shell leave it."""
    line = next(
        ln
        for ln in (ROOT / "Makefile").read_text().splitlines()
        if 'ssh -t "$(HOST)"' in ln
    )
    quoted = re.search(r'ssh -t "\$\(HOST\)" "(.*)"; \\$', line)
    assert quoted, line
    cmd = quoted.group(1).replace("\\$$", "\\$").replace("$$", "$")  # make's unescaping
    return cmd.replace("$d", d).replace("\\$", "$")  # the local shell's, inside "..."


def _run_remote(tmp_path: Path, shell: str, sudo_body: str, interrupt: bool) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    sudo = bindir / "sudo"
    sudo.write_text("#!/bin/sh\n" + sudo_body + "\n")
    sudo.chmod(0o755)
    d = tmp_path / "remote-tmp"
    d.mkdir(mode=0o700)
    token = d / "token"
    token.write_text(TOKEN)
    token.chmod(0o600)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    proc = subprocess.Popen(
        [shell, "-c", _remote_command(str(d))], env=env, start_new_session=True
    )
    time.sleep(1)
    if (
        interrupt
    ):  # Ctrl-C on the ssh -t terminal: SIGINT to the remote foreground process group
        os.killpg(proc.pid, signal.SIGINT)
    proc.wait(timeout=60)
    return token


@pytest.mark.parametrize("shell", ["bash", "dash"])
def test_control_remote_folder_removed_when_sudo_fails(
    tmp_path: Path, shell: str
) -> None:
    assert shutil.which(shell)
    token = _run_remote(tmp_path, shell, "exit 1", interrupt=False)  # wrong password x3
    assert not token.exists()


@pytest.mark.parametrize("shell", ["bash", "dash"])
def test_ctrl_c_at_the_remote_sudo_prompt_removes_the_token_from_the_host(
    tmp_path: Path, shell: str
) -> None:
    assert shutil.which(shell)
    token = _run_remote(tmp_path, shell, "exec sleep 30", interrupt=True)
    assert not token.exists(), f"token left behind at {token}"


# --- 2. A symlinked managed settings file ------------------------------------------------------


def test_control_regular_file_keeps_its_other_keys(
    tmp_path: Path, as_root: None
) -> None:
    path = tmp_path / "claude-code" / "managed-settings.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps({"permissions": {"deny": ["Bash(rm:*)"]}, "env": {"A": "1"}})
    )
    ct.cmd_set(path, None, ENDPOINT)
    data = json.loads(path.read_text())
    assert data["permissions"] == {"deny": ["Bash(rm:*)"]}
    assert data["env"]["A"] == "1"


def test_a_symlinked_managed_file_is_refused_and_both_ends_left_alone(
    tmp_path: Path, as_root: None
) -> None:
    """A managed file that links to a config-managed one: refused, so neither the link nor the
    file config management owns is changed behind its back."""
    real = tmp_path / "config" / "managed-settings.json"
    real.parent.mkdir()
    old = json.dumps({"env": {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://old:4317"}})
    real.write_text(old)
    path = tmp_path / "claude-code" / "managed-settings.json"
    path.parent.mkdir()
    path.symlink_to(real)

    with pytest.raises(SystemExit, match="symlink"):
        ct.cmd_set(path, None, ENDPOINT)

    assert path.is_symlink()
    assert real.read_text() == old


# --- 3. The managed directory's own mode -------------------------------------------------------


def _set_under_umask(tmp_path: Path, mask: int) -> Path:
    path = tmp_path / "claude-code" / "managed-settings.json"
    old = os.umask(mask)
    try:
        assert ct.cmd_set(path, None, ENDPOINT) == 0
    finally:
        os.umask(old)
    return path


def test_control_new_dir_is_traversable_under_umask_022(
    tmp_path: Path, as_root: None
) -> None:
    path = _set_under_umask(tmp_path, 0o022)
    assert path.parent.stat().st_mode & 0o005 == 0o005
    assert path.stat().st_mode & 0o777 == 0o644


def test_a_new_folder_under_a_restrictive_umask_is_still_enterable(
    tmp_path: Path, as_root: None
) -> None:
    """Under sudo with the operator's umask 077, the folder `set` makes is still enterable, so
    Claude Code, running as the user, can read the 0644 file."""
    path = _set_under_umask(tmp_path, 0o077)
    assert path.stat().st_mode & 0o777 == 0o644  # what set promises
    assert path.parent.stat().st_mode & 0o005 == 0o005, oct(path.parent.stat().st_mode)


# --- 4. The probe on a malformed HTTP answer ---------------------------------------------------


class _Garbled:
    def __init__(self, *a: object, **k: object) -> None:
        pass

    def request(self, *a: object, **k: object) -> None:
        pass

    def getresponse(self) -> None:
        raise http.client.BadStatusLine("SSH-2.0-OpenSSH_9.6")

    def close(self) -> None:
        pass


def test_control_post_status_reports_an_unreachable_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Refused(_Garbled):
        def getresponse(self) -> None:
            raise ConnectionRefusedError(111, "refused")

    monkeypatch.setattr(ct.http.client, "HTTPSConnection", Refused)
    assert ct.post_status("https://x.invalid/v1/metrics", "A=b").startswith(
        "unreachable"
    )


def test_a_non_http_answer_is_a_status_line_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ct.http.client, "HTTPSConnection", _Garbled)
    assert isinstance(ct.post_status("https://x.invalid/v1/metrics", "A=b"), str)


# --- 5. macOS /usr/bin/python3 3.9: the syntax (green control only) ----------------------------


def test_control_script_parses_as_python_3_9() -> None:
    ast.parse(SCRIPT.read_text(), feature_version=(3, 9))
