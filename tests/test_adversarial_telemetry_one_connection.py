"""Attacks on claude-telemetry's one shared connection: the recipe as the Makefile has it, run against
stand-ins for ssh and sudo that keep OpenSSH's own rules for a ControlPath and a dead master."""

import os
import re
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


def test_the_limits_outlast_a_slow_login_and_end_a_dead_connection() -> None:
    """Seen with a real sshd: no limit, and the cleanup waits on a silently dead connection; 10 to 15 s,
    and a slow login, a typed bastion password or a short outage fails the run."""
    recipe = r2._recipe(Path("/x"))

    def option(name: str) -> int:
        (value,) = re.findall(rf"-o{name}=(\d+)", recipe)
        return int(value)

    assert 45 <= option("ConnectTimeout") <= 90
    assert 45 <= option("ServerAliveInterval") * option("ServerAliveCountMax") <= 90
    # The far side's own clock: past a sudo prompt left open a while, and never far off.
    (wait,) = re.findall(r"\(sleep (\d+); ", recipe)
    assert 600 <= int(wait) <= 1800


# The network goes for good once the token is there; the far side's clock is $GO.
CUT_SSH = r2.SHARING_SSH.replace(
    'exec sh -c "$*"',
    'if [ -e "$CUT" ]; then exit 255; fi\n'
    'case "$*" in *umask*) : > "$CUT" ;; esac\n'
    'exec sh -c "$*"',
)
CLOCK = """#!/bin/sh
n=0
while [ ! -e "$GO" ] && [ $n -lt 300 ]; do /bin/sleep 0.1; n=$((n + 1)); done
"""


def test_a_token_the_cleanup_cannot_reach_is_named_and_removes_itself(
    tmp_path: Path,
) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("ssh", CUT_SSH), ("sleep", CLOCK)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    temp = tmp_path / "temp"
    temp.mkdir()
    go = tmp_path / "go"
    done = subprocess.run(
        ["dash", "-c", r2._recipe(_env(tmp_path))],
        env=dict(
            os.environ,
            PATH=f"{bindir}:{os.environ['PATH']}",
            TMPDIR=str(temp),
            ASKED=str(tmp_path / "asked"),
            SOCK=str(tmp_path / "sock"),
            CUT=str(tmp_path / "cut"),
            GO=str(go),
        ),
        timeout=60,
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode != 0
    (left,) = temp.iterdir()
    assert (left / "token").exists()
    assert str(left) in done.stderr
    go.touch()
    deadline = time.monotonic() + 10
    while left.exists():
        assert time.monotonic() < deadline, "the token is still there"
        time.sleep(0.05)


# A far side whose login file prints $BANNER on every command, leaves at once when LEAVES is set, has
# no room for a folder when FULL is set and none for the token when SHORT is. mktemp answers $ANSWER
# when that is set. With PICKY its login shell reads no sh but `exec`; with ELSEWHERE its login file
# opens another shell on a terminal, which then ends well.
ODD_SSH = """#!/bin/sh
tty=
while [ "${1#-}" != "$1" ]; do
  case "$1" in -Oexit) exit 0 ;; -t) tty=1 ;; esac
  shift
done
shift
cd "$FARHOME" || exit 255
[ -z "${LEAVES:-}" ] || exit 0
[ -z "$tty" ] || [ -z "${ELSEWHERE:-}" ] || exit 0
[ -z "${BANNER:-}" ] || printf '%s\\n' "$BANNER"
case "$*" in
  mktemp*)
    [ -z "${FULL:-}" ] || exit 1
    [ -z "${ANSWER:-}" ] || { echo "$ANSWER"; exit 0; }
    ;;
  *umask*)
    [ -z "${SHORT:-}" ] || ulimit -f 0
    case "$*" in "exec sh -c '"*) ;; *) [ -z "${PICKY:-}" ] || exit 1 ;; esac
    ;;
esac
exec sh -c "$*"
"""
KEPT = ["notes.txt", "thesis.txt"]


def _odd(tmp_path: Path, **far: str) -> tuple[int, list[str], str]:
    """The exit status, what is left in the far side's home, and what was said."""
    bindir, home, temp = tmp_path / "bin", tmp_path / "home", tmp_path / "temp"
    for folder in (bindir, home, temp):
        folder.mkdir()
    for name, body in (("ssh", ODD_SSH), ("sudo", "#!/bin/sh\nexit 0\n")):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    for name in KEPT:
        (home / name).write_text("work")
    done = subprocess.run(
        ["dash", "-c", r2._recipe(_env(tmp_path))],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "TMPDIR": str(temp),
            "FARHOME": str(home),
            **far,
        },
        timeout=60,
        check=False,
        capture_output=True,
        text=True,
    )
    return done.returncode, sorted(p.name for p in home.iterdir()), done.stderr


def test_control_a_plain_far_side_works(tmp_path: Path) -> None:
    rc, files, _ = _odd(tmp_path)
    assert (rc, files) == (0, KEPT)


@pytest.mark.parametrize("full", ["", "1"])
@pytest.mark.parametrize("banner", ["* Welcome *", "notes.txt", "{home}/notes.txt"])
def test_a_login_banner_removes_nothing(tmp_path: Path, banner: str, full: str) -> None:
    rc, files, said = _odd(
        tmp_path, BANNER=banner.format(home=tmp_path / "home"), FULL=full
    )
    assert rc != 0
    assert files == KEPT
    assert full or "REFUSING" in said


def test_a_login_that_runs_nothing_is_no_success(tmp_path: Path) -> None:
    rc, files, said = _odd(tmp_path, LEAVES="1")
    assert rc != 0
    assert files == KEPT
    assert "REFUSING" in said


@pytest.mark.parametrize("answer", ["notes.txt", "{home}", "{home}/notes.txt"])
def test_one_line_that_is_no_temp_folder_is_refused(
    tmp_path: Path, answer: str
) -> None:
    rc, files, said = _odd(tmp_path, ANSWER=answer.format(home=tmp_path / "home"))
    assert rc != 0
    assert files == KEPT
    assert "REFUSING" in said


def test_a_far_tmpdir_under_an_account_with_a_domain_works(tmp_path: Path) -> None:
    far = tmp_path / "bob@corp.example.com"
    far.mkdir()
    rc, _, said = _odd(tmp_path, TMPDIR=str(far))
    assert rc == 0, said
    assert list(far.iterdir()) == []


def test_the_login_shell_need_not_read_sh(tmp_path: Path) -> None:
    rc, files, _ = _odd(tmp_path, PICKY="1")
    assert (rc, files) == (0, KEPT)


def test_another_shell_on_the_terminal_is_no_success(tmp_path: Path) -> None:
    rc, _, said = _odd(tmp_path, ELSEWHERE="1")
    assert rc != 0
    assert "NOT SET" in said


def test_a_token_that_could_not_be_written_is_no_success(tmp_path: Path) -> None:
    rc, _, _ = _odd(tmp_path, SHORT="1")
    assert rc != 0


# At sudo it waits, and the cleanup's own ssh takes a second: each leaves a mark when it starts.
SLOW_SSH = r2.SHARING_SSH.replace(
    'exec sh -c "$*"',
    'if [ -n "$tty" ]; then : > "$MARKS.sudo"; sleep 30; fi\n'
    'case "$*" in rm*) : > "$MARKS.cleanup"; sleep 1 ;; esac\n'
    'exec sh -c "$*"',
)


@pytest.mark.parametrize("shell", ["dash", "bash"])
@pytest.mark.parametrize("second", [signal.SIGINT, signal.SIGHUP, signal.SIGTERM])
def test_a_second_signal_does_not_stop_the_cleanup(
    tmp_path: Path, shell: str, second: signal.Signals
) -> None:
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
    for step, sent in (("sudo", signal.SIGINT), ("cleanup", second)):
        deadline = time.monotonic() + 20
        while not (tmp_path / f"mark.{step}").exists():
            assert time.monotonic() < deadline, step
            time.sleep(0.05)
        os.killpg(proc.pid, sent)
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
