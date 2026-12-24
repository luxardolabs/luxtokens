"""Token figures for Trends' tokens view (pages/trends.html, measure=tokens): each token type over a
period, how much of the prompt the cache served, what caching saved at least, tokens per dollar,
output per session, and the tokens per repo, model or host with each one's daily line.

All from the history's day facts, so they follow the page's range and filters. Transport-
agnostic: the Trends view labels and draws them."""

from collections.abc import Mapping, Sequence
from datetime import date

from app.core.cache_prices import CACHE_PRICES, CachePrice
from app.models.enum_model import HistoryDimension, TrendGroup
from app.schemas.history_schema import (
    HistoryFacts,
    Measures,
    Period,
    TokenBar,
    TokenRow,
)
from app.services.core import history_core_service as history
from app.services.core.history_core_service import Filters
from app.services.core.trends_core_service import bucket_start

# The rows a token table shows, the most tokens first.
TABLE_ROWS = 10
PER_MILLION = 1_000_000


def all_tokens(m: Measures) -> int | None:
    """Every token, whatever its type, as every other page counts them; None when any part is
    unknown."""
    return m.tokens


def hit_rate(m: Measures) -> float | None:
    """The share of the prompt the cache served, in percent: cache read over cache read, input
    and cache write. None when one is unknown or no prompt was sent."""
    read, plain, write = m.cache_read_tokens, m.input_tokens, m.cache_write_tokens
    if read is None or plain is None or write is None:
        return None
    prompt = read + plain + write
    return None if prompt == 0 else 100 * read / prompt


def per_dollar(m: Measures) -> float | None:
    """Tokens per dollar spent; None without spend."""
    tokens = all_tokens(m)
    if tokens is None or m.usd is None or m.usd <= 0:
        return None
    return tokens / m.usd


def output_per_session(m: Measures) -> float | None:
    """Output tokens per session; None without sessions."""
    if m.output_tokens is None or not m.sessions:
        return None
    return m.output_tokens / m.sessions


def _floor_rates(prices: Sequence[CachePrice]) -> tuple[float, float]:
    """Per million tokens: the smallest a read saves against plain input, and the most a write
    costs over it, across the model's prompt-size tiers."""
    discount = min(p.input - p.read for p in prices)
    premium = max(max(p.write_5m, p.write_1h) - p.input for p in prices)
    return discount, premium


def saved_at_least(by_model: Mapping[str, Measures]) -> float | None:
    """What caching saved at the least, in USD: each model's reads at their smallest discount
    against plain input, less its writes at their highest premium. The metrics count cache
    writes without telling 5-minute from 1-hour ones, nor a long prompt from a short one, so
    each is priced the way that saves least: the figure never overstates. None when a model
    with cache tokens has no price, or a count is unknown."""
    total = 0.0
    for model, m in by_model.items():
        read, write = m.cache_read_tokens, m.cache_write_tokens
        if read is None or write is None:
            return None
        if read == 0 and write == 0:
            continue
        prices = CACHE_PRICES.get(model)
        if prices is None:
            return None
        discount, premium = _floor_rates(prices)
        total += (read * discount - write * premium) / PER_MILLION
    return total


def models(
    facts: HistoryFacts, period: Period, filters: Filters
) -> dict[str, Measures]:
    """The period's totals per model, under the filters."""
    return {
        line.value: line.measures
        for line in history.breakdown(facts, period, filters, HistoryDimension.MODEL)
    }


def bars(
    facts: HistoryFacts,
    period: Period,
    filters: Filters,
    group: TrendGroup,
    today: date,
) -> list[TokenBar]:
    """The period by day, week or month, as the Trends chart groups it."""
    per_bar: dict[date, dict[str, list[Measures]]] = {}
    partial: set[date] = set()
    for point in history.daily(facts, period, filters, HistoryDimension.MODEL):
        start = bucket_start(point.day, group)
        by_model = per_bar.setdefault(start, {})
        for model, measures in point.split.items():
            by_model.setdefault(model, []).append(measures)
        if point.day == today:
            partial.add(start)
    out = []
    for start, by_model in per_bar.items():
        summed = {m: history.add_measures(parts) for m, parts in by_model.items()}
        out.append(
            TokenBar(
                start=start,
                totals=history.add_measures(summed.values()),
                saved=saved_at_least(summed),
                partial=start in partial,
            )
        )
    return out


def table(
    facts: HistoryFacts,
    period: Period,
    filters: Filters,
    dimension: HistoryDimension,
) -> list[TokenRow]:
    """The dimension's values with the most tokens over the period, at most TABLE_ROWS, each
    with its tokens per day (a day it has none is 0)."""
    lines = history.breakdown(facts, period, filters, dimension)
    ranked = sorted(lines, key=lambda line: -(all_tokens(line.measures) or 0))
    shown = ranked[:TABLE_ROWS]
    points = history.daily(facts, period, filters, dimension)
    return [
        TokenRow(
            value=line.value,
            totals=line.measures,
            daily=[
                all_tokens(p.split[line.value]) if line.value in p.split else 0
                for p in points
            ],
        )
        for line in shown
    ]
