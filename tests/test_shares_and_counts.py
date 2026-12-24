"""Shares, contexts and counts that are never figures when unknown: a share of an unknown or
out-of-range total, a main agent's unknown context, a negative count; and a model named like
the chart's merged band keeps its own band. Each case has a control."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.usage_schema import SparkPoint
from app.services.core import usage_core_service as core
from app.services.views.dashboard_view_service import spend_chart
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _bars(html: str) -> list[tuple[str, str, str]]:
    """(label, usd, percent) of each row of Today's breakdown list."""
    out = []
    for li in html.split('<li class="slice-row">')[1:]:
        label = li.split('title="', 1)[1].split('"', 1)[0]
        nums = [s.split("</span>", 1)[0] for s in li.split('<span class="num')[1:]]
        out.append((label, nums[0].split(">", 1)[1], nums[1].split(">", 1)[1]))
    return out


def _share_legend(html: str) -> str:
    block = html.split('<div class="share">', 1)[1]
    return block.split('<p class="legend">', 1)[1].split("</p>", 1)[0]


# --- a share of an unknown or out-of-range total is – -----------------------------


@pytest.mark.parametrize(
    ("x_value", "luxpm_percent"),
    [(4.0, "67%"), (5e9, "–")],
    ids=["control-both-known", "x-unknown"],
)
async def test_a_known_bar_percent_is_not_a_figure_when_a_part_of_its_total_is_unknown(
    client: httpx.AsyncClient, reader: FakeReader, x_value: float, luxpm_percent: str
) -> None:
    """luxpm $8 beside x unknown (–): luxpm's share of today is unknown, yet it shows 100%."""
    seed(reader)
    reader.answer(
        core.Q_BREAKDOWN,
        [
            {"vcs.repository.name": "luxpm", "_value": 8.0},
            {"vcs.repository.name": "x", "_value": x_value},
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    bars = {label: pct for label, _usd, pct in _bars(r.text)}
    assert bars["luxpm"] == luxpm_percent, _bars(r.text)


@pytest.mark.parametrize(
    ("values", "known"),
    [((4e8, 4e8), True), ((6e8, 6e8), False)],
    ids=["control-total-in-range", "total-past-max-usd"],
)
async def test_bar_percents_are_not_figures_when_their_total_is_past_max_usd(
    client: httpx.AsyncClient,
    reader: FakeReader,
    values: tuple[float, float],
    known: bool,
) -> None:
    """Two rows each inside MAX_USD, their total past it: the total is unknown by the owner's rule
    (today shows –), but each bar still shows 50% of it."""
    seed(reader)
    a, b = values
    reader.answer(core.Q_TOTAL, [{"_value": a + b}])
    reader.answer(
        core.Q_BREAKDOWN,
        [
            {"vcs.repository.name": "a", "_value": a},
            {"vcs.repository.name": "b", "_value": b},
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    today = r.text.split('stat-label">today</span>', 1)[1].split("</span>", 2)[0]
    assert today.endswith("–") is not known, today
    percents = [pct for _label, _usd, pct in _bars(r.text)]
    assert ("50%" in percents) is known, percents


@pytest.mark.parametrize(
    ("subagent", "main_shown"),
    [(2.5, "main 80%"), (5e9, "main –")],
    ids=["control-both-known", "subagent-unknown"],
)
async def test_share_legend_is_not_a_figure_when_a_part_is_unknown(
    client: httpx.AsyncClient, reader: FakeReader, subagent: float, main_shown: str
) -> None:
    """main $10 beside subagent unknown: the legend reads "main 100% · subagent 0%"."""
    seed(reader)
    reader.answer(
        core.Q_SHARE,
        [
            {"query_source": "subagent", "_value": subagent},
            {"query_source": "main", "_value": 10.0},
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    legend = _share_legend(r.text)
    assert main_shown in legend, legend


# --- a main agent's unknown context is –, not blank -------------------------------------------


def _ctx_rows(now: datetime, main_input: object) -> list[dict[str, object]]:
    def req(source: str, inp: object, agent: str = "") -> dict[str, object]:
        attrs = {
            "query_source": source,
            "agent_id": agent,
            "model": "claude-opus-5-5",
            "input_tokens": inp,
            "cache_read_tokens": 100_000,
            "cache_creation_tokens": 0,
        }
        return {"_time": now, "session.id": "s1", "_value": json.dumps(attrs)}

    return [req("repl_main_thread", main_input), req("agent:task", "dirty", "a1")]


@pytest.mark.parametrize(
    ("main_input", "main_shown"),
    [(5, "100.0k"), ("dirty", "–")],
    ids=["control-clean-main", "dirty-main"],
)
async def test_a_dirty_main_context_is_shown_as_a_dash_like_a_subagents(
    client: httpx.AsyncClient, reader: FakeReader, main_input: object, main_shown: str
) -> None:
    seed(reader)
    now = datetime.now(UTC) - timedelta(seconds=30)
    reader.answer(core.Q_SESSION_SEEN, [{"session.id": "s1", "_time": now}])
    reader.answer(core.Q_CONTEXTS, _ctx_rows(now, main_input))
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    rows = r.text.split('<ul class="rows active">', 1)[1].split("</ul>", 1)[0]
    main_row, sub_row = rows.split('<li class="row">', 1)[1].split(
        '<li class="row sub">'
    )[:2]
    assert (
        '<span class="num dim">–</span>' in sub_row
    )  # the subagent's dirty context: –
    context = main_row.split('<span class="num">', 1)[1].split("</span>", 1)[0]
    assert context == main_shown, main_row


# --- a negative count is unknown ------------------------------------------------------


@pytest.mark.parametrize(
    ("output_tokens", "shown"),
    [(555, "555"), (-555, "–")],
    ids=["control-positive", "negative"],
)
async def test_a_negative_request_count_is_not_shown_as_a_figure(
    client: httpx.AsyncClient, reader: FakeReader, output_tokens: int, shown: str
) -> None:
    """Q_CACHE drops a request whose parsed count is below 0 as dirty; the ticker shows the same
    attributes' negative count as a figure."""
    seed(reader)
    now = datetime.now(UTC)
    attrs = {
        "model": "claude-opus-5-5",
        "cost_usd": 0.06,
        "output_tokens": output_tokens,
    }
    reader.answer(core.Q_REQUESTS, [{"_time": now, "_value": json.dumps(attrs)}])
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    ticker = r.text.split('<ul class="rows ticker">', 1)[1].split("</ul>", 1)[0]
    row = ticker.split('<li class="row">', 1)[1]
    out = row.split('<span class="num dim wide">')[2].split("</span>", 1)[0]
    assert out == shown, row


@pytest.mark.parametrize(
    ("commits", "shown"),
    [(2.0, "2 commits"), (-3.0, "– commits")],
    ids=["control-positive", "negative"],
)
async def test_a_negative_count_total_is_not_shown_as_a_figure(
    client: httpx.AsyncClient, reader: FakeReader, commits: float, shown: str
) -> None:
    seed(reader)
    reader.answer(
        core.Q_ACTIVITY,
        [{"_measurement": "claude_code.commit.count", "_value": commits}],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    assert shown in r.text


# --- a model named "other" keeps its own band --------------------------------


def _spark(models: list[tuple[str, float]]) -> list[SparkPoint]:
    at = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)
    return [SparkPoint(at=at, model=m, usd=usd) for m, usd in models]


@pytest.mark.parametrize(
    "first",
    ["claude-mythos-1", "other", "\x00other", "others"],
    ids=[
        "control-mythos",
        "model-named-other",
        "model-named-like-a-merged-band-key",
        "model-named-others",
    ],
)
def test_a_model_named_other_is_neither_lost_nor_drawn_twice(first: str) -> None:
    chart = spend_chart(
        _spark(
            [
                (first, 50.0),
                ("claude-opus-5-5", 10.0),
                ("claude-sonnet-5-5", 5.0),
                ("claude-haiku-5-5", 2.0),
                ("claude-fable-1", 1.0),
            ]
        )
    )
    labels = [layer.label for layer in chart.layers]
    assert len(labels) == len(set(labels)), labels
    total = sum(layer.usd or 0.0 for layer in chart.layers)
    assert total == 68.0, [(layer.label, layer.usd) for layer in chart.layers]


def test_models_named_other_and_others_both_shown_keep_distinct_labels() -> None:
    chart = spend_chart(
        _spark(
            [
                ("other", 50.0),
                ("others", 40.0),
                ("claude-opus-5-5", 30.0),
                ("claude-sonnet-5-5", 2.0),
                ("claude-haiku-5-5", 1.0),
            ]
        )
    )
    legend = [(layer.label, layer.usd) for layer in chart.layers]
    assert len({label for label, _ in legend}) == len(legend), legend
    assert legend[:3] == [("other", 50.0), ("others", 40.0), ("opus", 30.0)]
    assert sum(usd or 0.0 for _, usd in legend) == 123.0, legend
