"""Attacks on claude-telemetry's one shared connection: the recipe as the Makefile has it, run against
stand-ins for ssh and sudo that keep OpenSSH's own rules for a ControlPath and a dead master."""

import os
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests import test_adversarial_claude_telemetry_r2 as r2

# OpenSSH's rules, as a real 9.6 client showed them: a ControlPath given with -o is split at spaces, and
# the path with ssh's own 17-character suffix must fit a unix socket's 108 bytes.
STRICT_SSH = r2.SHARING_SSH.replace(
    "host=$1\n",
    'case "$sock" in\n'
    "  '\"'*'\"') sock=${sock#?}; sock=${sock%?} ;;\n"
    "  *' '*) echo 'keyword controlpath extra arguments at end of line' >&2; exit 255 ;;\n"
    "esac\n"
    'if [ $((${#sock} + 17)) -ge 108 ]; then echo "path too long for Unix domain socket" >&2; exit 255; fi\n'
    "host=$1\n",
    1,
).replace(
    'exec sh -c "$*"', 'TMPDIR=$REMOTE exec sh -c "$*"'
)  # the far side has its own


def _run(
    tmp_path: Path, recipe: str, temp: Path, ssh: str = STRICT_SSH
) -> tuple[int, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (
        ("ssh", ssh),
        ("scp", r2.ASKING_SCP),
        # sudo's python3 is not run: what it would be given is shown
        ("sudo", '#!/bin/sh\necho "ran $(wc -c < "$2")"\n'),
    ):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    temp.mkdir(exist_ok=True)
    remote = tmp_path / "remote"
    remote.mkdir()
    done = subprocess.run(
        ["dash", "-c", recipe],
        env=dict(
            os.environ,
            PATH=f"{bindir}:{os.environ['PATH']}",
            TMPDIR=str(temp),
            ASKED=str(tmp_path / "asked"),
            SOCK=str(tmp_path / "sock"),
            REMOTE=str(remote),
        ),
        timeout=60,
        check=False,
        capture_output=True,
        text=True,
    )
    return done.returncode, done.stdout + done.stderr


@pytest.fixture
def short() -> Iterator[Path]:
    """A folder with a short path: pytest's own are near a socket's limit."""
    made = subprocess.run(
        ["mktemp", "-d", "/tmp/a.XXXXXX"], capture_output=True, text=True, check=True
    )
    yield Path(made.stdout.strip())
    shutil.rmtree(made.stdout.strip())


def _env(tmp_path: Path) -> Path:
    prod_env = tmp_path / ".env.prod"
    prod_env.write_text(f"OTLP__TOKEN={r2.TOKEN}\n")
    return prod_env


def test_control_a_short_tmpdir_works(tmp_path: Path, short: Path) -> None:
    rc, out = _run(tmp_path, r2._recipe(_env(tmp_path)), short / "t")
    assert rc == 0, out


def test_a_tmpdir_with_a_space_works(tmp_path: Path, short: Path) -> None:
    rc, out = _run(tmp_path, r2._recipe(_env(tmp_path)), short / "my tmp")
    assert rc == 0, out


def test_a_long_tmpdir_works(tmp_path: Path, short: Path) -> None:
    rc, out = _run(tmp_path, r2._recipe(_env(tmp_path)), short / ("x" * 70))
    assert rc == 0, out


def test_a_dead_shared_connection_is_noticed() -> None:
    """Without ServerAliveInterval the cleanup waits on a silently dead master (seen with a real sshd:
    over 75 s, the token still on the remote)."""
    assert "ServerAliveInterval" in r2._recipe(Path("/x"))


# At sudo it waits, and the cleanup's own ssh takes a second: each leaves a mark when it starts.
SLOW_SSH = r2.SHARING_SSH.replace(
    'exec sh -c "$*"',
    'if [ -n "$tty" ]; then : > "$MARKS.sudo"; sleep 30; fi\n'
    'case "$*" in rm*) : > "$MARKS.cleanup"; sleep 1 ;; esac\n'
    'exec sh -c "$*"',
)


@pytest.mark.parametrize("shell", ["dash", "bash"])
def test_a_second_ctrl_c_does_not_stop_the_cleanup(tmp_path: Path, shell: str) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "ssh").write_text(SLOW_SSH)
    (bindir / "ssh").chmod(0o755)
    temp = tmp_path / "temp"
    temp.mkdir()
    sock = tmp_path / "sock"
    proc = subprocess.Popen(
        [shell, "-c", r2._recipe(_env(tmp_path))],
        env=dict(
            os.environ,
            PATH=f"{bindir}:{os.environ['PATH']}",
            TMPDIR=str(temp),
            ASKED=str(tmp_path / "asked"),
            SOCK=str(sock),
            MARKS=str(tmp_path / "mark"),
        ),
        start_new_session=True,
    )
    for step in ("sudo", "cleanup"):
        deadline = time.monotonic() + 20
        while not (tmp_path / f"mark.{step}").exists():
            assert time.monotonic() < deadline, step
            time.sleep(0.05)
        os.killpg(proc.pid, signal.SIGINT)
    assert proc.wait(timeout=30) != 0
    assert list(temp.iterdir()) == []
    folder = Path(sock.read_text().strip()).parent
    assert not folder.exists(), list(folder.iterdir())


# --- the change's own test, run on a broken recipe: it must fail ---------------------------------


def _own_test_passes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    edit: Callable[[str], str],
    sudo_fails: str = "",
) -> bool:
    whole = r2._recipe

    def broken(prod_env: Path) -> str:
        text = whole(prod_env)
        assert edit(text) != text, "the edit changed nothing"
        return edit(text)

    monkeypatch.setattr(r2, "_recipe", broken)
    try:
        r2.test_the_recipe_asks_for_the_ssh_password_once(tmp_path, "dash", sudo_fails)
    except AssertionError:
        return False
    return True


def test_control_the_own_test_sees_no_sharing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert not _own_test_passes(
        monkeypatch, tmp_path, lambda t: t.replace("-oControlPersist=60 ", "")
    )


def test_control_the_own_test_sees_no_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert not _own_test_passes(
        monkeypatch, tmp_path, lambda t: t.replace("ssh -Oexit", "true -Oexit")
    )


def test_the_own_test_sees_an_empty_script_copied(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert not _own_test_passes(
        monkeypatch, tmp_path, lambda t: t.replace(f"< {r2.SCRIPT}", "< /dev/null")
    )


def test_the_own_test_sees_a_lost_exit_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert not _own_test_passes(
        monkeypatch,
        tmp_path,
        lambda t: t.replace('rmdir "$c"', 'rmdir "$c"; exit 0'),
        sudo_fails="1",
    )
