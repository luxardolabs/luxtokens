"""The app's defaults name no one's machines: with METRIC_HOSTS unset it graphs no host, and an
InfluxDB is read only in the organisation INFLUX__ORG names. Each case has a control."""

import base64

import pytest
from pydantic import ValidationError

from app.core.config import Settings

TOKEN = base64.b64encode(bytes(range(64))).decode()
INFLUX = {"INFLUX__URL": "http://influx.invalid:8086", "INFLUX__TOKEN": TOKEN}


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for key in (
        "METRIC_HOSTS",
        "INFLUX__URL",
        "INFLUX__TOKEN",
        "INFLUX__ORG",
        "INFLUX__SYSTEM_BUCKET",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ALLOWED_HOSTS", "localhost")
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def test_with_metric_hosts_unset_no_host_is_graphed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _env(monkeypatch)
    assert Settings().metric_hosts == []


def test_control_metric_hosts_set_are_graphed_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _env(monkeypatch, METRIC_HOSTS="b.example,a.example")
    assert Settings().metric_hosts == ["b.example", "a.example"]


@pytest.mark.parametrize("org", [None, ""], ids=["org-unset", "org-empty"])
def test_an_influxdb_with_no_organisation_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, org: str | None
) -> None:
    _env(monkeypatch, **INFLUX, **({} if org is None else {"INFLUX__ORG": org}))
    with pytest.raises(ValidationError) as refused:
        Settings()
    assert "org" in str(refused.value)


def test_control_an_influxdb_with_its_organisation_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _env(monkeypatch, **INFLUX, INFLUX__ORG="my-org")
    influx = Settings().influx
    assert influx is not None
    assert influx.org == "my-org"
