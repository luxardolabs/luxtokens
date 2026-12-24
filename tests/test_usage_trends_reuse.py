"""The trends read's speed (LUXTOKENS-130's target: under 100 ms on a month of real history): an
answer is computed once per state of the history and reused until the history reads the store
again, with its clock-driven figures brought up to date; the filter menus rank values by spend
alone; and the inline sum adds exactly as the step-by-step bounded sum does."""

from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any

import pytest

from app.models.enum_model import HistoryDimension, RangePreset
from app.schemas.history_schema import HistoryChoice, Measures
from app.services.core import history_core_service as history
from app.services.core import usage_trends_core_service as api_trends
from app.services.core.usage_core_service import MAX_COUNT, MAX_USD, bounded_sum
from tests.test_history_core import HistoryReader, cost
from tests.test_trends import NOW, TODAY, seeded

__all__ = ["seeded"]  # the page tests' history, used as a fixture here

WEEK = HistoryChoice(range=RangePreset.D7)


def _counting(monkeypatch: pytest.MonkeyPatch, module: object, name: str) -> list[int]:
    calls: list[int] = []
    real: Callable[..., Any] = getattr(module, name)

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, counted)
    return calls


async def test_a_repeat_read_of_one_history_state_is_computed_once(
    seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    computed = _counting(monkeypatch, api_trends, "chart_parts")
    first = await api_trends.UsageTrendsCoreService.trends(WEEK, NOW)
    again = await api_trends.UsageTrendsCoreService.trends(
        WEEK, NOW + timedelta(seconds=5)
    )
    assert len(computed) == 1
    assert again.bars == first.bars and again.cards == first.cards


async def test_a_held_answer_brings_its_read_time_and_run_rate_up_to_date(
    seeded: HistoryReader,
) -> None:
    first = await api_trends.UsageTrendsCoreService.trends(WEEK, NOW)
    later = NOW + timedelta(seconds=30)
    again = await api_trends.UsageTrendsCoreService.trends(WEEK, later)
    assert again.read_at == later
    month_usd = history.totals(
        await history.history_core_service.facts(
            history.Period(first=TODAY.replace(day=1), last=TODAY), later
        ),
        history.Period(first=TODAY.replace(day=1), last=TODAY),
        {},
    ).usd
    assert again.run_rate == history.month_run_rate(month_usd, later)
    assert again.run_rate != first.run_rate


async def test_a_new_read_of_the_store_is_computed_again_with_its_figures(
    seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    computed = _counting(monkeypatch, api_trends, "chart_parts")
    first = await api_trends.UsageTrendsCoreService.trends(WEEK, NOW)
    seeded.cost.append(cost(TODAY, 5.0, repo="luxpm", model="claude-opus-5-5"))
    later = NOW + history.LIVE_TTL
    again = await api_trends.UsageTrendsCoreService.trends(WEEK, later)
    assert len(computed) == 2
    assert again.bars[-1].total == pytest.approx((first.bars[-1].total or 0.0) + 5.0)


async def test_another_history_is_never_answered_from_this_one(
    seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await api_trends.UsageTrendsCoreService.trends(WEEK, NOW)
    seeded.cost.append(cost(TODAY, 5.0, repo="luxpm", model="claude-opus-5-5"))
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    again = await api_trends.UsageTrendsCoreService.trends(WEEK, NOW)
    assert again.bars[-1].total == pytest.approx((first.bars[-1].total or 0.0) + 5.0)


async def test_the_filter_menus_rank_by_spend_without_summing_every_measure(
    seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts = await history.history_core_service.facts(
        history.Period(first=date(2026, 11, 1), last=TODAY), NOW
    )
    period = history.Period(first=date(2026, 11, 1), last=TODAY)
    summed = _counting(monkeypatch, history, "add_measures")
    offered = history.filter_values(facts, period, {}, HistoryDimension)
    assert summed == []
    for dimension, values in offered.items():
        ranked = [
            line.value
            for line in history.breakdown(facts, period, {}, dimension)[
                : history.FILTER_VALUES_SHOWN
            ]
        ]
        assert values == ranked


def _stepwise(parts: Iterable[Measures]) -> Measures:
    """The sum as `_add` makes it, one part at a time."""
    sums: dict[str, float | None] = dict.fromkeys(Measures.model_fields, 0.0)
    for part in parts:
        for f in Measures.model_fields:
            bound = MAX_USD if f == "usd" else MAX_COUNT
            sums[f] = bounded_sum((sums[f], getattr(part, f)), bound)
    return Measures(
        usd=sums["usd"],
        **{
            f: None if sums[f] is None else int(sums[f] or 0)
            for f in Measures.model_fields
            if f != "usd"
        },
    )


def _m(usd: float | None, tokens: int | None = 1) -> Measures:
    return Measures(
        usd=usd,
        input_tokens=tokens,
        output_tokens=2,
        cache_read_tokens=3,
        cache_write_tokens=4,
        lines_added=5,
        lines_removed=6,
        commits=7,
        sessions=8,
    )


@pytest.mark.parametrize(
    "parts",
    [
        [],
        [_m(1.5), _m(2.25)],
        [_m(None), _m(2.0)],
        [_m(2.0, None), _m(1.0)],
        [_m(-3.0), _m(1.0)],
        [_m(MAX_USD), _m(1.0), _m(-5.0)],
        [_m(1.0, MAX_COUNT), _m(1.0, 1)],
        [_m(float("nan")), _m(1.0)],
    ],
    ids=[
        "none",
        "plain",
        "unknown-spend",
        "unknown-count",
        "negative",
        "past-bound-stays-unknown",
        "count-past-bound",
        "nan",
    ],
)
def test_the_inline_sum_adds_as_the_stepwise_sum_does(parts: list[Measures]) -> None:
    got, want = history.add_measures(parts), _stepwise(parts)
    assert got.model_dump() == want.model_dump()
    assert history.spend(parts) == want.usd
