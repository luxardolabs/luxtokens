"""The scripts an operator runs once, as documented, and the migrations as an entry point: the whole
chain down and up again over a store that holds real-shaped and dirty rows, `make dev-sync`'s two
halves between two stores, the displays' JSON, and what `claude_telemetry.py` says of a settings file
it cannot use. Everything runs on the run's own throwaway database."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import settings
from tests.test_event_daily_zone import _materialized

ROOT = Path(__file__).resolve().parent.parent
TELEMETRY = ROOT / "scripts" / "claude_telemetry.py"
ENDPOINT = "https://luxtokens.example.net/api/v1/otlp"
TOKEN = "t" * 40

# What each child runs: asyncpg on the store named by DATABASE__URL, a JSON answer on stdout.
CHILD = r'''
import asyncio, hashlib, io, json, os, re, sys, uuid
from datetime import UTC, datetime, timedelta
import asyncpg

URL = os.environ["DATABASE__URL"].replace("+asyncpg", "")
DIRTY = [None, "", "NaN", "1e400", "-0", "12.5", 7, 3.25, True, {"a": 1}, [1], "\u202e\U0001f600", "9" * 400]
EVENTS = ["api_request", "tool_result", "tool_decision", "hook_execution_complete", "compaction",
          "subagent_completed", "mcp_server_connection", "skill_activated", "user_prompt", "never_seen"]
# One instant for every child of a test, so dev's older copy is of the same rows.
NOW = datetime.fromisoformat(os.environ.get("A4_NOW") or datetime.now(UTC).isoformat())


def key(*parts):
    return hashlib.md5(repr(parts).encode()).hexdigest()


def rows(first, last, per_day=26):
    """Events and metrics from `first` to `last` days ago, uneven, tags missing or odd."""
    events, metrics = [], []
    for day in range(last, first + 1):
        for n in range(per_day):
            at = NOW - timedelta(days=day, minutes=5 + n * 53)
            odd = DIRTY[(day + n) % len(DIRTY)]
            name = EVENTS[n % len(EVENTS)]
            host = None if n % 7 == 0 else "" if n % 7 == 1 else "h\u00f6st-%d" % (n % 3)
            attrs = {"duration_ms": odd, "ttft_ms": str(n), "user.email": "a@example.com" if n % 2 else "",
                     "user.id": "u1", "tool_name": "Bash", "decision": "reject", "success": "false",
                     "total_duration_ms": n, "num_non_blocking_error": odd, "pre_tokens": 10, "post_tokens": odd,
                     "effort": "high", "skill.name": "x" * 500, "status": "failed", "total_tokens": odd}
            events.append((at, name, "s%d" % (n % 4), host, "repo", None if n % 5 == 0 else "opus", odd if isinstance(odd, str) else None,
                           json.dumps(attrs), key("e", day, n)))
            metrics.append((at, None if n % 2 else at - timedelta(minutes=1), "claude_code.cost.usage", None, [0.1, -0.5, 0.0, 1e15][n % 4],
                            "s1", host, None, "opus", None, json.dumps({"odd": odd}), key("m", day, n)))
    return events, metrics


async def put(c, first, last):
    events, metrics = rows(first, last)
    await c.executemany("INSERT INTO claude_event (time,name,session_id,host_name,repository,model,body,attributes,series_key)"
                        " VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9) ON CONFLICT DO NOTHING", events)
    await c.executemany("INSERT INTO claude_metric (time,start_time,name,unit,value,session_id,host_name,repository,model,type,attributes,series_key)"
                        " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::jsonb,$12) ON CONFLICT DO NOTHING", metrics)


async def facts(c, since=None):
    out = {}
    for table in ("claude_event", "claude_metric"):
        where = "" if since is None else " WHERE time >= '%s'" % since.isoformat()
        out[table] = [str(v) for v in await c.fetchrow(
            "SELECT count(*), sum(hashtextextended((to_jsonb(t) - 'id')::text, 0)) FROM %s t%s" % (table, where))]
    return out


async def rollup(c):
    """The days on which the rollup and the raw events disagree, and how many days it has."""
    view = await c.fetchval("SELECT view_definition FROM"
                            " timescaledb_information.continuous_aggregates WHERE view_name = 'claude_event_daily'")
    zone = re.search(r"'([A-Za-z_]+/[A-Za-z_]+)'::text", view).group(1)
    got = await c.fetch("SELECT day, sum(n)::int n, sum(duration_ms_sum) d, sum(failures)::int f FROM claude_event_daily GROUP BY 1")
    raw = await c.fetch("SELECT time_bucket(INTERVAL '1 day', time, $1::text) AS day, count(*)::int n FROM claude_event GROUP BY 1", zone)
    a, b = {r["day"]: r["n"] for r in got}, {r["day"]: r["n"] for r in raw}
    return {"zone": zone, "days": len(a), "rolled": {d.isoformat(): n for d, n in a.items()},
            "wrong": sorted(d.isoformat() for d in set(a) | set(b) if a.get(d) != b.get(d)),
            "sums": [str(round(sum(r["d"] or 0 for r in got), 3)), sum(r["f"] for r in got)]}


async def main(what, *args):
    c = await asyncpg.connect(URL)
    await c.execute("SET timezone = 'UTC'")
    try:
        if what == "put":
            await put(c, int(args[0]), int(args[1]))
        elif what == "compress":
            return {"n": len(await c.fetch("SELECT compress_chunk(c, if_not_compressed => true) FROM show_chunks('claude_event', older_than => now() - interval '7 days') c"
                                           " UNION ALL SELECT compress_chunk(c, if_not_compressed => true) FROM show_chunks('claude_metric', older_than => now() - interval '7 days') c"))}
        elif what == "refresh":
            await c.execute("CALL refresh_continuous_aggregate('claude_event_daily', now() - interval '%d days', now())" % int(args[0]))
        elif what == "facts":
            return await facts(c)
        elif what == "facts-since":
            return await facts(c, datetime.fromisoformat(args[0]))
        elif what == "rollup":
            return await rollup(c)
        elif what == "drop-raw":
            return {"n": len(await c.fetch("SELECT drop_chunks('claude_event', older_than => now() - interval '30 days')"))}
        elif what == "empty":
            await c.execute("TRUNCATE claude_event, claude_metric")
            await c.execute("CALL refresh_continuous_aggregate('claude_event_daily', NULL, NULL)")
        elif what == "user":
            await c.execute("INSERT INTO users (id, username, password_hash) VALUES ($1, $2, 'old')", uuid.uuid4(), args[0])
        elif what == "users":
            return [list(r) for r in await c.fetch("SELECT username, password_hash, must_change_password,"
                                                   " sessions_valid_after IS NOT NULL, devices_valid_after IS NOT NULL FROM users")]
        elif what == "copy":
            out = io.BytesIO()
            sql = sys.stdin.read().strip()
            assert sql.startswith("COPY (") and sql.endswith(") TO STDOUT (FORMAT binary);"), sql
            await c.copy_from_query(sql[len("COPY ("):-len(") TO STDOUT (FORMAT binary);")], output=out, format="binary")
            sys.stdout.buffer.write(out.getvalue())
            return None
        elif what == "displays":
            for n, (name, frames, crash, uptime) in enumerate(json.loads(args[0])):
                device = uuid.uuid4()
                await c.execute("INSERT INTO device (id, mac_address, hardware_model, status, api_key_prefix, api_key_hash, name, brightness_day,"
                                " brightness_night, night_start_hour, night_end_hour, theme_pack, theme_scheme, auto_update, firmware_version)"
                                " VALUES ($1,$2,'d1001','active',$3,'h',$4,60,20,22,7,'ember','dark',true,'v1')", device, "02:00:00:00:00:%02x" % n, str(n), name)
                await c.execute("INSERT INTO device_telemetry (device_id, time, firmware_version, uptime_seconds, reset_reason, firmware_updated, errors, page_frames, crash)"
                                " VALUES ($1, now() - interval '1 hour', 'v1', $2, 'no-such-reason', false, '[]', $3::jsonb, $4::jsonb)",
                                device, uptime, json.dumps(frames), json.dumps(crash))
        return {}
    finally:
        await c.close()


got = asyncio.run(main(*sys.argv[1:]))
if got is not None:
    print(json.dumps(got))
'''


def _module(name: str, source: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Store:
    """The run's own database, and the operator's commands run on it as processes."""

    def __init__(self, child: Path) -> None:
        self.child = child
        self.env = {
            **os.environ,
            "ENVIRONMENT": "dev",
            "A4_NOW": datetime.now(UTC).isoformat(),
        }

    def run(self, *args: str, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, *args],
            input=stdin,
            capture_output=True,
            timeout=300,
            check=False,
            cwd=ROOT,
            env=self.env,
        )

    def do(self, *args: str) -> Any:
        done = self.run(str(self.child), *args)
        assert done.returncode == 0, done.stderr.decode()[-3000:]
        return json.loads(done.stdout)


@pytest.fixture
def store(real_commits: None, tmp_path: Path) -> Store:
    child = tmp_path / "child.py"
    child.write_text(CHILD)
    return Store(child)


# ── the migrations, over a store with rows, in the test's rolled-back transaction ────────────────

DOWN = [
    "019_device_waiting_keys",
    "018_event_daily_group_indexes",
    "017_user_devices_valid_after",
    "013_event_daily_request_tags",
    "012_device_page_frames",
    "010_event_daily_rollup",
    "009_telemetry_compression",
    "008_playlist_show_countdown",
    "001_claude_telemetry",
]


def _child_module(folder: Path) -> ModuleType:
    """The child's own row and count helpers, for the test's connection."""
    source = folder / "child_helpers.py"
    source.write_text(CHILD.split("async def main(", maxsplit=1)[0])
    return _module("child_helpers", source)


@pytest.mark.parametrize(
    "zone", ["America/Chicago", "Europe/Berlin", "Pacific/Auckland"]
)
async def test_the_chain_down_and_up_again_keeps_every_row_and_day(
    zone: str, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    helpers = await asyncio.to_thread(_child_module, tmp_path)
    raw = (await (await db.connection()).get_raw_connection()).driver_connection
    monkeypatch.setattr(settings, "default_timezone", zone)

    async def alembic(direction: str, revision: str) -> None:
        def go(session: Session) -> None:
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes["connection"] = session.connection()
            getattr(command, direction)(config, revision)

        await db.run_sync(go)

    async def materialize() -> None:
        """What a refresh stores; a refresh itself cannot run in a transaction."""
        table, partial = await _materialized(db)
        await db.execute(text(f"INSERT INTO {table} SELECT * FROM {partial}"))

    async def compress() -> int:
        made = [
            await raw.fetch(
                "SELECT compress_chunk(c, if_not_compressed => true) FROM show_chunks"
                f"('{table}', older_than => now() - interval '7 days') c"
            )
            for table in ("claude_event", "claude_metric")
        ]
        return sum(map(len, made))

    await alembic("downgrade", "012_device_page_frames")
    await helpers.put(raw, 24, 0)
    assert await compress() > 0
    await materialize()
    before = await helpers.facts(raw)
    await alembic("upgrade", "head")
    assert await helpers.facts(raw) == before
    head = await helpers.rollup(raw)
    assert head["zone"] == zone and head["days"] > 20 and head["wrong"] == []
    if (
        zone != "America/Chicago"
    ):  # there the rebuilt view is still the one filled above
        await materialize()
    for revision in DOWN:
        await alembic("downgrade", revision)
        assert await helpers.facts(raw) == before, revision
        if revision[:3] >= "010":
            assert (await helpers.rollup(raw))["wrong"] == [], revision
    await alembic("upgrade", "head")
    assert await helpers.facts(raw) == before
    assert await helpers.rollup(raw) == head


# ── make dev-sync: its two halves as processes, prod's rows and then dev's in the run's store ────


def _counts(done: subprocess.CompletedProcess[bytes]) -> dict[str, Any]:
    assert done.returncode == 0, done.stderr.decode()[-3000:]
    assert done.stdout == b""
    said: dict[str, Any] = json.loads(done.stderr.decode().strip().splitlines()[-1])
    return said


@pytest.mark.parametrize("days", [7, 29])
def test_a_sync_copies_the_window_whole_once_and_rolls_it_up(
    days: int, store: Store
) -> None:
    tables = ("claude_metric", "claude_event")
    script = ("-m", "app.scripts.dev_sync")
    store.do("put", "33", "0")
    store.do("compress")
    streams = {}
    for table in tables:
        said = store.run(*script, "export-sql", "--table", table, "--days", str(days))
        assert said.returncode == 0, said.stderr.decode()[-3000:]
        copied = store.run(str(store.child), "copy", stdin=said.stdout)
        assert copied.returncode == 0, copied.stderr.decode()[-3000:]
        streams[table] = copied.stdout
    # What prod holds from each hour of the first day on: compared where the import says it began.
    began = (datetime.now(UTC) - timedelta(days=days) + timedelta(hours=1)).isoformat()
    prod = store.do("facts-since", began)
    store.do("empty")
    # Dev holds an older copy: rolled up, compressed, its oldest raw events dropped.
    store.do("put", "34", "12")
    store.do("refresh", "36")
    store.do("compress")
    old = store.do("rollup")["rolled"]
    store.do("drop-raw")
    for table in tables:
        args = ("import", "--table", table, "--days", str(days))
        got = _counts(store.run(*script, *args, stdin=streams[table]))
        assert 0 < got["stored"] <= got["read"]
        again = _counts(store.run(*script, *args, stdin=streams[table]))
        assert (again["read"], again["stored"]) == (got["read"], 0)
        assert store.do("facts-since", began)[table] == prod[table]
    rolled = store.do("rollup")
    assert not [d for d, n in old.items() if rolled["rolled"].get(d, 0) < n], (
        "a rolled-up day was lost"
    )
    assert not [d for d in rolled["wrong"] if d > began]


# ── the displays' JSON ───────────────────────────────────────────────────────────────────────────


def test_the_displays_reports_are_json_alone_whatever_is_stored(store: Store) -> None:
    good = {"screen": 13, "page": "trends", "first_ms": 150}
    displays = [
        ["Desk \u202e\U0001f600\n\x1b[31m", [good], {"lines": ["\x1b[2J", 5, None]}, 9],
        [None, {"screen": 1}, ["lines"], -5],
        ["b", [good, 5, None, [good], {**good, "first_ms": -1}], {"lines": {}}, 10**18],
        ["c", None, None, None],
    ]
    store.do("displays", json.dumps(displays))
    for script in ("device_frames", "device_crashes"):
        done = store.run("-m", f"app.scripts.{script}")
        assert done.returncode == 0, done.stderr.decode()[-3000:]
        report = json.loads(done.stdout)
        assert {d["name"] for d in report} == {d[0] for d in displays}
        assert b"\x1b" not in done.stdout


# ── the password reset ───────────────────────────────────────────────────────────────────────────


def test_a_reset_prints_the_password_once_and_logs_neither_it_nor_an_unknown_name(
    store: Store,
) -> None:
    store.do("user", "owner")
    unknown = store.run("-m", "app.cli", "reset-password", "nobody")
    assert unknown.returncode == 1 and store.do("users")[0][1:3] == ["old", False]
    done = store.run("-m", "app.cli", "reset-password", "owner")
    assert done.returncode == 0, done.stderr.decode()[-3000:]
    printed = (done.stdout + done.stderr).decode()
    password = printed.split("Temporary password for owner: ")[1].split()[0]
    assert printed.count(password) == 1
    [[name, held, *flags]] = store.do("users")
    assert name == "owner" and held != "old" and password not in held
    assert held not in printed and flags == [True, True, True]


# ── claude_telemetry.py and a settings file it cannot use ────────────────────────────────────────


ct = _module("claude_telemetry_a4", TELEMETRY)
KEPT = {"permissions": {"deny": ["WebFetch"]}, "env": {"KEEP": "1"}}
FILES = {
    "control": json.dumps(KEPT).encode(),
    "list": b"[]",
    "bom": b"\xef\xbb\xbf" + json.dumps(KEPT).encode(),
    "trailing-comma": b'{"env": {"KEEP": "1",}}',
    "comment": b'// ours\n{"env": {}}',
    "empty": b"",
    "utf-16": json.dumps(KEPT).encode("utf-16"),
}


@pytest.fixture
def managed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "ClaudeCode" / "managed-settings.json"
    path.parent.mkdir()
    monkeypatch.setattr(ct, "managed_path", lambda *_: path)
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ct, "probe", lambda *_: {"metrics": "200", "logs": "200"})
    (tmp_path / "token").write_text(TOKEN)
    return path


def _run(command: str, tmp_path: Path) -> object:
    """What the command ends with: its exit code, or the message it stops with."""
    argv = [command, "--endpoint", ENDPOINT]
    if command == "set":
        argv += ["--token-file", str(tmp_path / "token")]
    try:
        return ct.main(argv)
    except SystemExit as refused:
        return refused.code


@pytest.mark.parametrize("command", ["set", "check"])
@pytest.mark.parametrize("held", ["list", "trailing-comma", "comment"])
def test_a_settings_file_that_does_not_parse_is_named_and_left_alone(
    held: str,
    command: str,
    managed: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A line naming the file and what to do, before the token is sent anywhere."""
    sent: list[object] = []
    monkeypatch.setattr(ct, "probe", lambda *a: sent.append(a))
    managed.write_bytes(FILES[held])
    assert str(managed) in str(_run(command, tmp_path))
    assert managed.read_bytes() == FILES[held]
    assert sent == []


@pytest.mark.parametrize("held", ["control", "bom", "utf-16", "empty"])
def test_a_settings_file_claude_code_reads_is_read_and_its_keys_kept(
    held: str, managed: Path, tmp_path: Path
) -> None:
    managed.write_bytes(FILES[held])
    assert _run("check", tmp_path) == 1
    assert _run("set", tmp_path) == 0
    now = json.loads(managed.read_text())
    assert now["env"]["OTEL_EXPORTER_OTLP_ENDPOINT"] == ENDPOINT
    if held != "empty":
        assert now["env"]["KEEP"] == "1"
        assert now["permissions"] == KEPT["permissions"]
    assert _run("check", tmp_path) == 0


@pytest.mark.parametrize(
    "over",
    [
        {"env": {"OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": "https://old.example.net"}},
        {"env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "0"}},
        {"otelHeadersHelper": "/opt/old/headers.sh"},
    ],
    ids=["endpoint", "switched-off", "helper"],
)
def test_a_drop_in_over_the_managed_file_is_named(
    over: dict[str, object],
    managed: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Claude Code merges managed-settings.d/*.json over the file: `check` passes on the file
    alone, and with one that changes the telemetry fails; `set` then writes nothing."""
    folder = managed.parent / "managed-settings.d"
    folder.mkdir()
    (folder / "10-other.json").write_text(json.dumps(KEPT))
    (folder / ".50-hidden.json").write_text(json.dumps(over))
    assert _run("set", tmp_path) == 0
    assert _run("check", tmp_path) == 0
    written = managed.read_bytes()
    (folder / "50-old.json").write_text(json.dumps(over))
    capsys.readouterr()
    for asked in ("check", "set"):
        assert _run(asked, tmp_path) == 1
        assert str(folder / "50-old.json") in capsys.readouterr().out
    assert managed.read_bytes() == written


def test_a_headers_helper_is_turned_off_and_reported(
    managed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A helper's headers replace the token's, one in a user's own settings too, unless the
    managed file sets it to none."""
    env = ct.intake_env(TOKEN, ENDPOINT)
    managed.write_text(json.dumps({"env": env}))
    assert _run("check", tmp_path) == 0
    assert "otelHeadersHelper is not turned off" in capsys.readouterr().out
    managed.write_text(json.dumps({"env": env, "otelHeadersHelper": "/opt/h.sh"}))
    assert _run("check", tmp_path) == 1
    assert "differs  otelHeadersHelper" in capsys.readouterr().out
    assert _run("set", tmp_path) == 0
    assert json.loads(managed.read_text())["otelHeadersHelper"] == ""
    capsys.readouterr()
    assert _run("check", tmp_path) == 0
    assert "otelHeadersHelper" not in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["full-disk", "no-owner"])
def test_a_write_that_fails_leaves_the_old_file_whole(
    fault: str, managed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    managed.write_bytes(FILES["control"])

    def fail(*_a: object, **_k: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(
        *((ct.json, "dump") if fault == "full-disk" else (ct.os, "chown")), fail
    )
    with pytest.raises(OSError):
        ct.main(
            ["set", "--endpoint", ENDPOINT, "--token-file", str(tmp_path / "token")]
        )
    assert managed.read_bytes() == FILES["control"]
    assert not [p for p in managed.parent.iterdir() if TOKEN in p.read_text()]


@pytest.mark.parametrize(
    "endpoint",
    [
        pytest.param(ENDPOINT, id="control"),
        pytest.param("https://luxtokens.example.net:port/api/v1/otlp", id="port"),
        pytest.param("https://[::1/api/v1/otlp", id="bracket"),
        pytest.param("luxtokens.example.net/api/v1/otlp", id="no-scheme"),
    ],
)
def test_a_mistyped_endpoint_is_a_status_line(
    endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(_self: object) -> None:
        raise OSError("no network")

    monkeypatch.setattr(ct.http.client.HTTPSConnection, "connect", down)
    said = ct.post_status(f"{endpoint}/v1/logs", f"Authorization=Bearer {TOKEN}")
    assert said.startswith(("refused", "unreachable")) and TOKEN not in said
