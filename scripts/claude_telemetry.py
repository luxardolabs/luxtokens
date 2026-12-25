"""Point this machine's Claude Code telemetry at luxtokens, or check where it points.

    sudo python3 claude_telemetry.py set --endpoint URL [--token-file FILE]
    python3 claude_telemetry.py check [--endpoint URL]

Claude Code takes its telemetry from the `env` of its settings, and the system-wide managed
settings outrank every user's `~/.claude/settings.json`. So `set` writes the managed file, the
one Claude Code obeys whoever runs it:

    macOS  /Library/Application Support/ClaudeCode/managed-settings.json
    Linux  /etc/claude-code/managed-settings.json

`set` tests the intake with the token first and writes nothing unless both endpoints answer 200.
It then backs the file up (when there is one), replaces every OTEL_* key with luxtokens' set,
keeps every other key and the file's mode, owner and group (a new file is 0644, so Claude Code
running as the user can read it), and makes the managed folder enterable by everyone. A managed
file or folder that is a symlink is refused. The token is asked for without echo, or read from
--token-file. URL is the server's OTLP intake, `https://<its host>/api/v1/otlp`. `check` reads the
file and tests the endpoint and token it names (with --endpoint, it must name that one).

Standard library only, Python 3.9+ (macOS's /usr/bin/python3), no repo checkout needed:
`make claude-telemetry HOST=<ssh host>` copies it to a machine and runs it there.
"""

from __future__ import annotations

import argparse
import getpass
import http.client
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

MANAGED = {
    "darwin": Path("/Library/Application Support/ClaudeCode/managed-settings.json"),
    "linux": Path("/etc/claude-code/managed-settings.json"),
}
FILE_MODE = 0o644


def managed_path(platform: str = sys.platform) -> Path:
    """The managed settings file Claude Code reads on this platform."""
    for prefix, path in MANAGED.items():
        if platform.startswith(prefix):
            return path
    raise SystemExit(
        f"unsupported platform {platform!r}: only macOS and Linux have managed settings"
    )


def intake_env(token: str, endpoint: str) -> dict[str, str]:
    """Every env key Claude Code needs to send luxtokens its metrics and events."""
    return {
        "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
        "OTEL_METRICS_EXPORTER": "otlp",
        "OTEL_LOGS_EXPORTER": "otlp",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
        "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint,
        "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization=Bearer {token}",
        "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "delta",
        "OTEL_METRICS_INCLUDE_REPOSITORY": "true",
        "OTEL_RESOURCE_INCLUDE_HOST": "1",
    }


def merged(settings: dict[str, object], token: str, endpoint: str) -> dict[str, object]:
    """`settings` with every OTEL_* key replaced by the intake's; every other key is kept.

    An OTEL_* key left behind (a per-signal endpoint, an old header) would override or garble the
    intake's, so none survives.
    """
    old = settings.get("env")
    if old is not None and not isinstance(old, dict):
        raise SystemExit(
            "the settings file's env is not an object: fix it by hand first"
        )
    env = {k: v for k, v in (old or {}).items() if not k.startswith("OTEL_")}
    env.update(intake_env(token, endpoint))
    return {**settings, "env": env}


def post_status(url: str, header: str, timeout: float = 10) -> str:
    """POST an empty export to `url` with `header` ("Name=value"): its status, or why none came."""
    name, _, value = header.partition("=")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return f"refused: {url} is not an https URL"
    conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request(
            "POST", parts.path, b"{}", {name: value, "Content-Type": "application/json"}
        )
        return str(conn.getresponse().status)
    except http.client.HTTPException as exc:
        return f"no HTTP answer ({exc!r}): is {parts.hostname} luxtokens?"
    except OSError as exc:
        return f"unreachable ({exc}): is this machine on the LAN or the VPN?"
    except ValueError:  # after OSError: a refused certificate is both
        # Its text holds the header, token and all.
        return (
            "not sent: the header holds a character HTTP does not carry (a line break?)"
        )
    finally:
        conn.close()


def probe(endpoint: str, header: str) -> dict[str, str]:
    """The intake's answer to an empty metrics and logs export: "200" each when all is well."""
    return {
        sig: post_status(f"{endpoint}/v1/{sig}", header) for sig in ("metrics", "logs")
    }


def read_settings(path: Path) -> dict[str, object]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise SystemExit(f"{path} is not a JSON object: fix it by hand first")
    return data


def write_settings(path: Path, settings: dict[str, object]) -> tuple[Path | None, int]:
    """Write `settings` to `path` atomically and back up the old file: (the backup, the mode).

    A managed file or folder that is a symlink is refused before anything changes: the file it
    leads to is someone else's to manage. An existing file keeps its mode, owner and group, so a
    file kept 0600 is never opened to other users and one a user could read stays readable; a
    new one is 0644. The managed folder is made enterable by everyone: a 0644 file in a 0700
    folder (a strict umask under sudo) is still unreadable to Claude Code.
    """
    folder = path.parent
    for link in (folder, path):
        if link.is_symlink():
            raise SystemExit(
                f"{link} is a symlink: change the file it leads to by hand"
            )
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    dir_mode = folder.stat().st_mode & 0o7777
    if dir_mode & 0o055 != 0o055:
        folder.chmod(dir_mode | 0o055)
    backup = None
    mode = FILE_MODE
    owner = None
    if path.exists():
        st = path.stat()
        mode, owner = st.st_mode & 0o777, (st.st_uid, st.st_gid)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        shutil.copy2(path, backup)
        backup.chmod(0o600)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(settings, fh, indent=2)
            fh.write("\n")
        os.chmod(tmp, mode)
        if owner is not None:
            os.chown(tmp, *owner)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return backup, mode


def read_token(token_file: str | None) -> str:
    """The token from `token_file`, else a no-echo prompt."""
    if token_file:
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            # Not its name: a token given in place of a file would be shown.
            raise SystemExit(
                f"the --token-file cannot be read ({exc.strerror}): nothing changed"
            ) from None
    else:
        token = getpass.getpass("luxtokens OTLP token: ").strip()
    if not token or any(c.isspace() for c in token):
        raise SystemExit("no token, or a token with whitespace in it: nothing changed")
    if any(c in ",;%" for c in token):
        raise SystemExit(
            "a token with a comma, semicolon or percent sign in it: Claude Code reads its header "
            "setting as a comma-separated, percent-decoded list, and would send another token. "
            "Nothing changed"
        )
    return token


def header_token(header: str) -> str:
    """The token in an "Authorization=Bearer <token>" header, or ""."""
    name, _, value = header.partition("=")
    scheme, _, token = value.partition(" ")
    return token if name == "Authorization" and scheme == "Bearer" else ""


def report(probes: dict[str, str]) -> bool:
    for sig, status in probes.items():
        note = {"200": "ok", "401": "the token is wrong"}.get(status, "")
        print(f"  {sig:<8} {status}{'  ' + note if note else ''}")
    return all(s == "200" for s in probes.values())


def cmd_set(path: Path, token_file: str | None, endpoint: str) -> int:
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        print(f"{path} belongs to root: run this with sudo")
        return 2
    token = read_token(token_file)
    print(f"testing the token against {endpoint}")
    if not report(probe(endpoint, f"Authorization=Bearer {token}")):
        print(f"nothing changed: {path} is as it was")
        return 1
    backup, mode = write_settings(path, merged(read_settings(path), token, endpoint))
    print(f"wrote    {path} (mode {mode:o})")
    if not mode & 0o004:
        print(
            "         only root can read it: right only where Claude Code runs as root"
        )
    print(f"backup   {backup}" if backup else "backup   none: the file is new")
    print(
        "done. Claude Code reads its settings when it starts: exit each running session and"
    )
    print("resume it (claude --resume) to send to luxtokens.")
    return 0


def cmd_check(path: Path, expected: str | None = None) -> int:
    print(f"file     {path}")
    try:
        env = read_settings(path).get("env") or {}
    except PermissionError:
        print("         it or its folder is not readable by this user: run with sudo")
        return 1
    if not isinstance(env, dict):
        print("         its env is not an object")
        return 1
    endpoint = str(env.get("OTEL_EXPORTER_OTLP_ENDPOINT", ""))
    header = str(env.get("OTEL_EXPORTER_OTLP_HEADERS", ""))
    print(f"endpoint {endpoint or '(none)'}")
    token = header_token(header)
    print(f"token    …{token[-4:]}" if len(token) > 8 else "token    (none)")
    want = intake_env(token, expected or endpoint)
    wrong = sorted(k for k, v in want.items() if env.get(k) != v)
    wrong += sorted(k for k in env if k.startswith("OTEL_") and k not in want)
    if wrong:
        print(f"differs  {', '.join(wrong)}")
        print("         not luxtokens' settings: run set")
        return 1
    mode = path.stat().st_mode & 0o777
    print(f"mode     {mode:o}")
    if not mode & 0o004:
        print(
            "         only root can read it: right only where Claude Code runs as root"
        )
    return 0 if report(probe(endpoint, header)) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_set = sub.add_parser(
        "set", help="point Claude Code at luxtokens (sudo)", allow_abbrev=False
    )
    p_set.add_argument(
        "--endpoint",
        required=True,
        help="the server's OTLP intake, https://<its host>/api/v1/otlp",
    )
    p_set.add_argument(
        "--token-file",
        help="file holding the token (else a no-echo prompt)",
    )
    p_set.add_argument("--token", nargs="?", const="", help=argparse.SUPPRESS)
    p_check = sub.add_parser(
        "check", help="show and test where Claude Code sends telemetry"
    )
    p_check.add_argument("--endpoint", help="the intake the file must name")
    args = parser.parse_args(argv)
    path = managed_path()
    if args.command == "set" and args.token is not None:
        print(
            "a token on the command line is kept in the shell's history: nothing changed."
        )
        print("Give it at the prompt, or in a file with --token-file.")
        return 2
    if args.command == "set":
        return cmd_set(path, args.token_file, args.endpoint)
    return cmd_check(path, args.endpoint)


if __name__ == "__main__":
    sys.exit(main())
