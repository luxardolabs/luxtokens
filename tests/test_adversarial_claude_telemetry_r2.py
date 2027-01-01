"""Adversarial round 2: scripts/claude_telemetry.py and the claude-telemetry recipe, attacked again."""

from __future__ import annotations

import importlib.util
import json
import os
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
    spec = importlib.util.spec_from_file_location("claude_telemetry_adv2", SCRIPT)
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


# --- 1. --token-file is only read -------------------------------------------------------------


def test_a_used_token_file_is_left_as_it_was(tmp_path: Path, as_root: None) -> None:
    tok = tmp_path / "token"
    tok.write_text(TOKEN + "\n")
    path = tmp_path / "claude-code" / "managed-settings.json"
    assert ct.cmd_set(path, str(tok), ENDPOINT) == 0
    assert tok.read_text() == TOKEN + "\n"


def test_a_rejected_token_file_is_not_deleted(tmp_path: Path, as_root: None) -> None:
    """The operator's honest mistake, `--token-file .env.prod`: refused, and .env.prod stays."""
    env_prod = tmp_path / ".env.prod"
    env_prod.write_text(f"DATABASE__PASSWORD=secret\nOTLP__TOKEN={TOKEN}\n")
    path = tmp_path / "claude-code" / "managed-settings.json"
    with pytest.raises(SystemExit, match="nothing changed"):
        ct.cmd_set(path, str(env_prod), ENDPOINT)
    assert not path.exists()
    assert env_prod.exists(), "the rejected --token-file (.env.prod) was deleted"


# --- 2. an existing file keeps its mode ------------------------------------------------------


def test_control_a_new_file_is_0644(tmp_path: Path, as_root: None) -> None:
    path = tmp_path / "claude-code" / "managed-settings.json"
    tok = tmp_path / "t"
    tok.write_text(TOKEN)
    assert ct.cmd_set(path, str(tok), ENDPOINT) == 0
    assert path.stat().st_mode & 0o777 == 0o644


def test_a_0600_file_holding_other_secrets_is_not_made_world_readable(
    tmp_path: Path, as_root: None
) -> None:
    """A managed file kept 0600 keeps its mode, so a key `set` keeps (here an API key) stays
    readable by root alone."""
    path = tmp_path / "claude-code" / "managed-settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"env": {"ANTHROPIC_API_KEY": "sk-ant-secret"}}))
    path.chmod(0o600)
    tok = tmp_path / "t"
    tok.write_text(TOKEN)
    assert ct.cmd_set(path, str(tok), ENDPOINT) == 0
    data = json.loads(path.read_text())
    assert data["env"]["ANTHROPIC_API_KEY"] == "sk-ant-secret"
    assert path.stat().st_mode & 0o004 == 0, (
        f"sk-ant-secret now in a {path.stat().st_mode & 0o777:o} file"
    )


# --- 3. a managed file linking into a private folder is refused -----------------------------


def test_control_the_managed_folder_is_opened(tmp_path: Path, as_root: None) -> None:
    path = tmp_path / "claude-code" / "managed-settings.json"
    path.parent.mkdir(mode=0o700)
    tok = tmp_path / "t"
    tok.write_text(TOKEN)
    assert ct.cmd_set(path, str(tok), ENDPOINT) == 0
    assert path.parent.stat().st_mode & 0o005 == 0o005


def test_a_linked_files_private_folder_is_not_opened_to_everyone(
    tmp_path: Path, as_root: None
) -> None:
    """The managed file links into the admin's private 0700 config folder (with other files):
    refused, and that private folder stays 0700."""
    private = tmp_path / "root-config"
    private.mkdir(mode=0o700)
    (private / "other-secret.env").write_text("X=1")
    real = private / "managed-settings.json"
    real.write_text("{}")
    path = tmp_path / "claude-code" / "managed-settings.json"
    path.parent.mkdir()
    path.symlink_to(real)
    tok = tmp_path / "t"
    tok.write_text(TOKEN)
    with pytest.raises(SystemExit, match="symlink"):
        ct.cmd_set(path, str(tok), ENDPOINT)
    assert private.stat().st_mode & 0o777 == 0o700, oct(private.stat().st_mode & 0o777)


# --- 4. Ctrl-C before ssh -t has a remote tty leaves no token -------------------------------


def _recipe(prod_env: Path) -> str:
    lines = (ROOT / "Makefile").read_text().splitlines()
    start = lines.index(next(ln for ln in lines if ln.startswith("claude-telemetry:")))
    body: list[str] = []
    for ln in lines[start + 2 :]:
        if not ln.startswith("\t"):
            break
        body.append(ln[1:])
    text = "\n".join(body).lstrip("@")
    text = text.replace("$(HOST)", "fakehost").replace(
        "$(PROD_ENV_FILE)", str(prod_env)
    )
    text = text.replace("$(TELEMETRY_SCRIPT)", str(SCRIPT))
    return text.replace("$$", "$")


FAKE_SSH = """#!/bin/sh
tty=
while [ "${1#-}" != "$1" ]; do [ "$1" = -t ] && tty=1; shift; done
shift
if [ -n "$tty" ]; then
  : > "$MARK"
  [ -n "${SLOW_T:-}" ] && sleep 30
fi
exec sh -c "$*"
"""
FAKE_SCP = """#!/bin/sh
shift
exec cp "$1" "${2#*:}"
"""
FAKE_SUDO = '#!/bin/sh\nexec "$@"\n'


def _run_recipe(tmp_path: Path, shell: str, interrupt: bool) -> list[Path]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("ssh", FAKE_SSH), ("scp", FAKE_SCP), ("sudo", FAKE_SUDO)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    remote = tmp_path / "remote-tmp"
    remote.mkdir()
    prod_env = tmp_path / ".env.prod"
    prod_env.write_text(f"OTLP__TOKEN={TOKEN}\n")
    mark = tmp_path / "ssh-t-started"
    env = dict(
        os.environ,
        PATH=f"{bindir}:{os.environ['PATH']}",
        TMPDIR=str(remote),
        MARK=str(mark),
        SLOW_T="1" if interrupt else "",
    )
    proc = subprocess.Popen(
        [shell, "-c", _recipe(prod_env)], env=env, start_new_session=True
    )
    if interrupt:
        for _ in range(100):
            if mark.exists():
                break
            time.sleep(0.1)
        assert mark.exists()
        os.killpg(proc.pid, signal.SIGINT)  # Ctrl-C while ssh -t is still connecting
    proc.wait(timeout=60)
    return list(remote.rglob("token"))


@pytest.mark.parametrize("shell", ["dash", "bash"])
def test_control_recipe_leaves_no_token_on_the_remote(
    tmp_path: Path, shell: str
) -> None:
    assert shutil.which(shell)
    assert _run_recipe(tmp_path, shell, interrupt=False) == []


@pytest.mark.parametrize("shell", ["dash", "bash"])
def test_ctrl_c_while_ssh_t_connects_leaves_no_token_on_the_remote(
    tmp_path: Path, shell: str
) -> None:
    assert shutil.which(shell)
    left = _run_recipe(tmp_path, shell, interrupt=True)
    assert left == [], f"token left on the remote: {left}"


# --- 5. One connection, so one password prompt --------------------------------------------------

# An ssh that "asks for the password" (a line in $ASKED) unless it is given the socket of a
# connection that is still open, as OpenSSH's ControlMaster=auto with ControlPersist does.
SHARING_SSH = """#!/bin/sh
sock= share= persist= tty= end=
while [ "${1#-}" != "$1" ]; do
  case "$1" in
    -oControlPath=*) sock=${1#*=} ;;
    -oControlMaster=auto) share=1 ;;
    -oControlPersist=*) persist=1 ;;
    -Oexit) end=1 ;;
    -t) tty=1 ;;
  esac
  shift
done
host=$1
shift
[ -z "$sock" ] || echo "$sock" > "$SOCK"
if [ -n "$end" ]; then rm -f "$sock"; exit 0; fi
if [ -z "$sock" ] || [ ! -e "$sock" ]; then
  echo "$host" >> "$ASKED"
  if [ -n "$sock" ] && [ -n "$share" ] && [ -n "$persist" ]; then : > "$sock"; fi
fi
if [ -n "$tty" ] && [ -n "${SUDO_FAILS:-}" ]; then exit 1; fi
exec sh -c "$*"
"""
# A sudo that runs nothing: it ends well only when given the whole script, and the token in a file
# nobody else can read.
CHECKING_SUDO = """#!/bin/sh
for last; do :; done
cmp "$2" "$SCRIPT" && [ "$(stat -c %a "$last")" = 600 ] && [ "$(cat "$last")" = "$TOKEN" ]
"""
ASKING_SCP = """#!/bin/sh
echo scp >> "$ASKED"
shift
exec cp "$1" "${2#*:}"
"""


@pytest.mark.parametrize("shell", ["dash", "bash"])
@pytest.mark.parametrize("sudo_fails", ["", "1"])
def test_the_recipe_asks_for_the_ssh_password_once(
    tmp_path: Path, shell: str, sudo_fails: str
) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (
        ("ssh", SHARING_SSH),
        ("scp", ASKING_SCP),
        ("sudo", CHECKING_SUDO),
    ):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    temp = tmp_path / "temp"  # the remote's temporary folder
    temp.mkdir()
    prod_env = tmp_path / ".env.prod"
    prod_env.write_text(f"OTLP__TOKEN={TOKEN}\n")
    asked = tmp_path / "asked"
    sock = tmp_path / "sock"
    done = subprocess.run(
        [shell, "-c", _recipe(prod_env)],
        env=dict(
            os.environ,
            PATH=f"{bindir}:{os.environ['PATH']}",
            TMPDIR=str(temp),
            ASKED=str(asked),
            SUDO_FAILS=sudo_fails,
            SOCK=str(sock),
            SCRIPT=str(SCRIPT),
            TOKEN=TOKEN,
        ),
        timeout=60,
        check=False,
    )
    assert asked.read_text().splitlines() == ["fakehost"]
    assert done.returncode == (1 if sudo_fails else 0)  # the remote run's own
    assert list(temp.iterdir()) == []
    assert not Path(
        sock.read_text().strip()
    ).parent.exists()  # the socket's folder here
