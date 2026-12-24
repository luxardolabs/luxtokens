"""The trends read's `filter_values` (docs/API.md): each filter dimension's values a client can
offer, as the Trends page's filter menu offers them: in the range, under the other dimensions'
filters, the most spent first, the chosen ones always among them, at most FILTER_VALUES_SHOWN,
and a dimension with one value (or none) and nothing chosen left out."""

import httpx
import pytest

from app.services.core import history_core_service as history
from tests.test_usage_trends_api import _data, client, seeded

__all__ = ["client", "seeded"]  # fixtures


async def test_each_dimension_lists_its_values_most_spent_first(
    client: httpx.AsyncClient,
) -> None:
    values = (await _data(client, range="7d"))["filter_values"]
    # Nov 27 - Dec 3: luxpm 40, luxwx 2 + 10.
    assert values["repo"] == ["luxpm", "luxwx"]
    # A token row has no host tag: it is a value too, "(none)".
    assert values["host"] == ["host10.example.net", "host11.example.net", "(none)"]
    assert values["model"][:2] == ["claude-opus-5-5", "claude-haiku-5-5"]
    assert all(isinstance(v, str) for vs in values.values() for v in vs)


async def test_a_dimension_reads_its_values_under_the_other_filters(
    client: httpx.AsyncClient,
) -> None:
    values = (await _data(client, range="7d", repo="luxwx"))["filter_values"]
    # The repo row keeps every repo (its own filter is not applied to itself).
    assert values["repo"] == ["luxpm", "luxwx"]
    # luxwx ran on one host only: nothing to choose between, so no host filter.
    assert "host" not in values


async def test_a_chosen_value_is_listed_even_with_no_spend_in_the_range(
    client: httpx.AsyncClient,
) -> None:
    values = (await _data(client, range="7d", host="nowhere"))["filter_values"]
    assert "nowhere" in values["host"]


async def test_at_most_the_menus_count_per_dimension(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history, "FILTER_VALUES_SHOWN", 2)
    values = (await _data(client, range="7d"))["filter_values"]
    assert values["host"] == ["host10.example.net", "host11.example.net"]
