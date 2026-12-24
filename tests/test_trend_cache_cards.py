"""The trends read's cache cards: the share of the prompt the cache served and what caching saved
at the least, over the range and the period before, whatever the measure, as web Trends shows
them with the tokens measure."""

import pytest

from app.schemas.history_schema import Measures, PeriodTotals
from app.services.core import token_figures_core_service as token_figures
from app.services.core.usage_trends_core_service import period_cards

OPUS = "claude-opus-5-5"


def _period(read: int, plain: int, write: int, model: str = OPUS) -> PeriodTotals:
    m = Measures(cache_read_tokens=read, input_tokens=plain, cache_write_tokens=write)
    return PeriodTotals(totals=m, by_model={model: m})


def test_the_hit_rate_and_the_saving_against_the_period_before() -> None:
    now, before = _period(900_000, 50_000, 50_000), _period(600_000, 200_000, 200_000)
    cards = period_cards(now, before)
    assert cards.cache_hit_percent.value == pytest.approx(90.0)
    assert cards.cache_hit_percent.previous == pytest.approx(60.0)
    assert cards.cache_hit_percent.change_percent == pytest.approx(50.0)
    # The same figure web Trends shows: token_figures' floor estimate.
    assert cards.cache_saved_usd.value == token_figures.saved_at_least(now.by_model)
    assert cards.cache_saved_usd.value is not None and cards.cache_saved_usd.value > 0


def test_with_no_period_before_there_is_nothing_to_compare() -> None:
    cards = period_cards(_period(1, 1, 1), None)
    assert cards.cache_hit_percent.previous is None
    assert cards.cache_hit_percent.change_percent is None
    assert cards.cache_saved_usd.previous is None


def test_no_prompt_has_no_hit_rate_and_an_unpriced_model_no_saving() -> None:
    cards = period_cards(_period(0, 0, 0), None)
    assert cards.cache_hit_percent.value is None
    unpriced = period_cards(_period(10, 1, 1, model="a-model-with-no-price"), None)
    assert unpriced.cache_saved_usd.value is None
