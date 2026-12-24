"""Attacked: a required INFLUX__ORG and an empty METRIC_HOSTS default, against the
entry points and readers that set or use them. Each case has a control."""

import re
import secrets
from pathlib import Path

import pytest

from app.core.config import Settings
from app.models.enum_model import DevicePage
from app.services.core import usage_core_service as core
from app.services.core.device_core_service import offered_pages, standard_pages
from tests.conftest import FakeReader, snapshot_with

ROOT = Path(__file__).resolve().parent.parent
HOST_QUERIES = (core.Q_HOST_CPU, core.Q_HOST_MEM, core.Q_HOST_NOW)
_LINE = re.compile(r'^\s*f?"([A-Z_]+)=(.*?)\\n"\s*$')


def _screens_env() -> dict[str, str]:
    """The app env `make screens` (scripts/screens/run.sh) writes, its secrets filled in."""
    env: dict[str, str] = {}
    for line in (ROOT / "scripts/screens/run.sh").read_text().splitlines():
        if m := _LINE.match(line):
            env[m.group(1)] = re.sub(
                r"\{[^}]*\}", lambda _: secrets.token_urlsafe(32), m.group(2)
            )
    assert "INFLUX__URL" in env and "DATABASE__URL" in env, env.keys()
    return env


def _apply(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for key in (
        "INFLUX__URL",
        "INFLUX__TOKEN",
        "INFLUX__ORG",
        "INFLUX__SYSTEM_BUCKET",
        "INFLUX__TIMEOUT_MS",
        "METRIC_HOSTS",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def test_make_screens_stack_env_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """`make screens` runs `alembic upgrade head` and the app with run.sh's env: it must start."""
    _apply(monkeypatch, _screens_env())
    Settings()


def test_control_make_screens_env_with_an_org_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _apply(monkeypatch, {**_screens_env(), "INFLUX__ORG": "screens-org"})
    assert Settings().influx is not None


def test_make_screens_stack_draws_the_hosts_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The screens/pixel check covered Today's hosts section; with METRIC_HOSTS unset it has none."""
    _apply(monkeypatch, {**_screens_env(), "INFLUX__ORG": "screens-org"})
    assert Settings().metric_hosts != [], "make screens no longer renders any host"


def test_no_metric_hosts_offers_no_hosts_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """InfluxDB set, METRIC_HOSTS unset (the new default): the Hosts screen has nothing to draw."""
    assert core.settings.influx is not None
    monkeypatch.setattr(core.settings, "metric_hosts", [])
    assert DevicePage.HOSTS not in offered_pages()
    assert DevicePage.HOSTS not in standard_pages()


def test_control_metric_hosts_set_offers_the_hosts_screen() -> None:
    assert core.settings.influx is not None and core.settings.metric_hosts
    assert DevicePage.HOSTS in offered_pages()


async def test_no_metric_hosts_asks_influx_nothing(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core.settings, "metric_hosts", [])
    snap = await snapshot_with(reader, {})
    asked = [q for q, _ in reader.received if q in HOST_QUERIES]
    assert snap.hosts == []
    assert asked == [], f"{len(asked)} InfluxDB host queries with no host to graph"


async def test_control_metric_hosts_set_reads_them(reader: FakeReader) -> None:
    snap = await snapshot_with(reader, {})
    assert {q for q, _ in reader.received if q in HOST_QUERIES} == set(HOST_QUERIES)
    assert snap.hosts
