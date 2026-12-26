"""GET /trends under hard inputs: its comparisons, its projection, the saving's chart, its
hour map under odd filters, and what one URL or one export makes the page cost."""

import asyncio
import random
import re
import threading
from collections.abc import AsyncIterator, Iterable
from datetime import UTC, date, datetime, timedelta
from html import unescape
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import HistoryDimension, RangePreset
from app.schemas.history_schema import HistoryChoice, HistoryFacts
from app.services.core import history_core_service as history
from app.services.core import token_figures_core_service as tokens
from app.services.core import usage_trends_core_service as api_trends
from app.services.core.first_day_core_service import first_day_core_service
from app.services.views import trends_view_service as trends
from tests.conftest import signed_in_client
from tests.store_rows import SESSIONS, TOKENS, cost, insert, metric

ZONE = ZoneInfo("America/Chicago")
OPUS = "claude-opus-5-5"
UNPRICED = "claude-haiku-4-5-20251001"


def chicago(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return datetime(year, month, day, hour, tzinfo=ZONE).astimezone(UTC)


class Clock:
    def __init__(self) -> None:
        self.now = chicago(2026, 12, 3, 14)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    held = Clock()
    monkeypatch.setattr(trends, "utc_now", lambda: held.now)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    return held


@pytest_asyncio.fixture
async def client(db: AsyncSession, clock: Clock) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


async def _page(client: httpx.AsyncClient, **params: str) -> str:
    r = await client.get("/trends", params=params)
    assert r.status_code == 200, r.text[:300]
    return r.text


def _card(html: str, label: str) -> str:
    """A card's text: its value and its change."""
    found = re.search(
        rf'<span class="stat-label">{re.escape(label)}</span>(.*?)</div>', html, re.S
    )
    assert found, f"no card {label}"
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", found.group(1))).split())


def _compare(html: str) -> str:
    found = re.search(r'<p class="compare">(.*?)</p>', html, re.S)
    assert found
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", found.group(1))).split())


def _section(html: str, title: str) -> str:
    """A section's markup, from its title to the next section's end."""
    assert title in html
    at = html.index(f">{title}<") if f">{title}<" in html else html.index(title)
    return html[at:].split("</section>")[0]


# ── 1. The 7-day range against the seven days before ─────────────────────────────────────────


@pytest.mark.parametrize("day", [8, 7], ids=["control-the-8th", "the-7th"])
async def test_seven_days_compare_with_the_seven_before(
    client: httpx.AsyncClient, db: AsyncSession, clock: Clock, day: int
) -> None:
    """$10 a day, but $40 a day in February's last week: March 1 to 7 is a fall from $280."""
    clock.now = chicago(2027, 3, day, 23)
    at = date(2027, 1, 20)
    while at <= date(2027, 3, day):
        usd = 40.0 if date(2027, 2, 22) <= at <= date(2027, 2, 28) else 10.0
        await insert(db, cost(chicago(at.year, at.month, at.day), usd, model=OPUS))
        at += timedelta(days=1)
    html = await _page(client, range="7d")
    first = date(2027, 3, day) - timedelta(days=13)
    assert f"vs Feb {first.day} – " in _compare(html), (
        f"{_compare(html)}: {_card(html, 'spend')}"
    )


@pytest.mark.parametrize("day", [29, 30], ids=["control-the-29th", "the-30th"])
async def test_thirty_days_compare_with_thirty_days(
    client: httpx.AsyncClient, clock: Clock, day: int
) -> None:
    clock.now = chicago(2027, 3, day, 23)
    said = _compare(await _page(client, range="30d"))
    assert "30 days" in said, said


@pytest.mark.parametrize("day", [2, 1], ids=["control-the-2nd", "the-1st"])
async def test_the_month_on_its_first_day_compares_as_its_own_row_says(
    client: httpx.AsyncClient, clock: Clock, day: int
) -> None:
    """The "this month" row and the "month" range are the same days; docs/reference/figures.md: a
    part month is compared with the same days of the month before."""
    clock.now = chicago(2027, 3, day, 23)
    html = await _page(client, range="mtd")
    row = html.split("this month</span>")[1].split("</div>")[0]
    assert "vs Feb 1" in row
    assert "vs Feb 1" in _compare(html), _compare(html)


@pytest.mark.parametrize(
    ("day", "before"),
    [(date(2027, 2, 27), "Jan 1 – Jan 27"), (date(2027, 2, 28), "Jan 1 – Jan 31")],
    ids=["control-the-27th", "the-28th"],
)
async def test_this_month_is_compared_in_one_way_on_its_last_day(
    client: httpx.AsyncClient, clock: Clock, day: date, before: str
) -> None:
    """A whole short month against the whole month before, in the row and in the range."""
    clock.now = chicago(day.year, day.month, day.day, 9)
    html = await _page(client, range="mtd")
    row = unescape(html.split("this month</span>")[1].split("</div>")[0])
    assert f"vs {before}" in row
    assert f"vs {before}" in _compare(html), _compare(html)


# ── 2. The change of a figure that can be below zero ─────────────────────────────────────────


@pytest.mark.parametrize("before", ["gain", "loss"], ids=["control-gain", "loss"])
async def test_a_saving_that_rose_is_not_a_fall(
    client: httpx.AsyncClient, db: AsyncSession, clock: Clock, before: str
) -> None:
    """The day before wrote the cache and hardly read it (a loss), today reads it: more saved."""
    yesterday, today = chicago(2026, 12, 2), chicago(2026, 12, 3, 13)
    if before == "loss":
        old = metric(TOKENS, yesterday, 1_000_000, model=OPUS, kind="cacheCreation")
    else:
        old = metric(TOKENS, yesterday, 1_000_000, model=OPUS, kind="cacheRead")
    await insert(
        db, old, metric(TOKENS, today, 10_000_000, model=OPUS, kind="cacheRead")
    )
    html = await _page(
        client,
        **{
            "range": "custom",
            "from": "2026-12-03",
            "to": "2026-12-03",
            "measure": "tokens",
        },
    )
    card = _card(html, "saved by caching, at least")
    assert card.startswith("$38.00")
    assert "▼" not in card, card


# ── 3. The month's pace when the data starts within it ───────────────────────────────────────


@pytest.mark.parametrize("starts", [1, 20], ids=["control-the-1st", "the-20th"])
async def test_the_pace_of_a_steady_spend_is_that_spend(
    client: httpx.AsyncClient,
    db: AsyncSession,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    starts: int,
) -> None:
    """$24 a day, a dollar an hour, from the data's first hour (Chicago midnight) to noon on
    December 25. At that pace December ends at $24 x its days with data."""
    start = chicago(2026, 12, starts, 0)
    monkeypatch.setattr(first_day_core_service, "_first", start)
    clock.now = chicago(2026, 12, 25, 12)
    hours = int((clock.now - start).total_seconds() // 3600)
    await insert(
        db,
        *(cost(start + timedelta(hours=n), 1.0, model=OPUS) for n in range(hours)),
    )
    said = _compare(await _page(client, range="mtd"))
    found = re.search(r"on pace for \$([\d,.]+)", said)
    assert found, said
    pace = float(found.group(1).replace(",", ""))
    assert pace == pytest.approx(24.0 * (32 - starts), rel=0.02), said


# ── 4. The saving's chart says what its card says ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("model", "kind"),
    [(OPUS, "cacheRead"), (UNPRICED, "cacheRead"), (OPUS, "cacheCreation")],
    ids=["control-saved", "unpriced-model", "loss"],
)
async def test_a_saving_unknown_or_below_zero_is_not_nothing(
    client: httpx.AsyncClient, db: AsyncSession, model: str, kind: str
) -> None:
    await insert(
        db,
        cost(chicago(2026, 12, 2), 2.0, model=model),
        metric(TOKENS, chicago(2026, 12, 2), 1_000_000, model=model, kind=kind),
    )
    html = await _page(client, range="7d", measure="tokens")
    card = _card(html, "saved by caching, at least")
    chart = html.split('data-section="saved"')[-1].split("</figure>")[0]
    if chart == html:
        chart = html.split("each write priced at its highest rate")[1].split(
            "</figure>"
        )[0]
    assert "Nothing in this range." not in chart, f"the card says {card}"


# ── 5. A week or month cut by the range's start ──────────────────────────────────────────────


@pytest.mark.parametrize("day", [28, 25], ids=["control-whole-weeks", "cut-week"])
async def test_a_week_the_range_cuts_is_marked(
    client: httpx.AsyncClient, db: AsyncSession, clock: Clock, day: int
) -> None:
    """$10 a day; every bar of a week that is over is $70, or marked as part of a week."""
    clock.now = chicago(2027, 3, day, 23)
    at = date(2027, 2, 1)
    while at <= date(2027, 3, day):
        await insert(db, cost(chicago(at.year, at.month, at.day), 10.0, model=OPUS))
        at += timedelta(days=1)
    # Two weeks ending on Sunday the 28th, or on Thursday the 25th.
    first = date(2027, 3, day) - timedelta(days=13)
    html = await _page(
        client,
        **{
            "range": "custom",
            "from": first.isoformat(),
            "to": f"2027-03-{day}",
            "group": "week",
        },
    )
    bars = re.findall(
        r'<g class="col( partial)?"[^>]*><title>(week of [^:]*): ([^<]*)</title>', html
    )
    assert bars
    wrong = [b for b in bars if not b[0] and b[2] != "$70.00"]
    assert not wrong, wrong


# ── 6. The figures against the store's own points ────────────────────────────────────────────


async def test_control_every_token_figure_is_the_stores_across_dst(
    db: AsyncSession, clock: Clock
) -> None:
    rng = random.Random(246)
    kinds = ("input", "output", "cacheRead", "cacheCreation", "odd", None)
    for change in (date(2027, 3, 14), date(2027, 11, 7)):
        middle = chicago(change.year, change.month, change.day, 2)
        points = [
            (
                middle + timedelta(minutes=rng.randrange(-8000, 8000)),
                rng.randrange(1, 90_000),
                rng.choice(["a", "b", " ", "", None]),
                rng.choice([OPUS, "claude-haiku-5-5"]),
                rng.choice(kinds),
            )
            for _ in range(500)
        ]
        await insert(
            db,
            *(
                metric(TOKENS, at, n, repo=repo, model=model, kind=kind)
                for at, n, repo, model, kind in points
            ),
        )
        period = history.Period(
            first=change - timedelta(days=2), last=change + timedelta(days=2)
        )
        facts = await history.HistoryCoreService().facts(
            period, middle + timedelta(days=9)
        )
        for chosen in ((), ("a",), ("(none)",), (" ", "b")):
            mine = [
                p
                for p in points
                if period.first <= p[0].astimezone(ZONE).date() <= period.last
                and (not chosen or (p[2] or "(none)") in chosen)
            ]
            filters = {HistoryDimension.REPO: chosen}
            total = history.totals(facts, period, filters)
            assert total.tokens == sum(p[1] for p in mine)
            by = {
                k: sum(p[1] for p in mine if p[4] == k)
                for k in ("input", "cacheRead", "cacheCreation")
            }
            assert tokens.hit_rate(total) == pytest.approx(
                100 * by["cacheRead"] / sum(by.values())
            )
            saved = 0.0
            for model, discount, premium in (
                (OPUS, 3.80, 4.00),
                ("claude-haiku-5-5", 0.09, 0.50),
            ):
                read = sum(p[1] for p in mine if p[3] == model and p[4] == "cacheRead")
                wrote = sum(
                    p[1] for p in mine if p[3] == model and p[4] == "cacheCreation"
                )
                saved += (read * discount - wrote * premium) / 1e6
            assert tokens.saved_at_least(
                tokens.models(facts, period, filters)
            ) == pytest.approx(saved)


# ── 7. The hour map under the page's own filters ─────────────────────────────────────────────


@pytest.mark.parametrize("repo", ["luxpm", "(none)"], ids=["control", "named-none"])
async def test_the_hours_add_up_to_the_bars(
    client: httpx.AsyncClient, db: AsyncSession, clock: Clock, repo: str
) -> None:
    await insert(
        db,
        cost(chicago(2026, 12, 2), 5.0, repo=repo, model=OPUS),
        cost(chicago(2026, 12, 2), 9.0, repo="else", model=OPUS),
    )
    html = await _page(client, range="7d", repo=repo)
    assert _card(html, "spend").startswith("$5.00")
    assert "Wed 12 PM (12:00): $5.00" in html


async def _many(db: AsyncSession, days: int, per_day: int) -> None:
    """What `days * per_day` points of one or a few exports store: each its own repo, $0.01."""
    await db.execute(
        text(
            """
            INSERT INTO claude_metric
                (time, name, value, repository, model, attributes, series_key)
            SELECT CAST(:last AS timestamptz) - d * interval '1 day',
                   'claude_code.cost.usage', 0.01, 'r' || n, 'claude-opus-5-5', '{}',
                   md5(d || '-' || n)
            FROM generate_series(0, :days - 1) d, generate_series(1, :per_day) n
            """
        ),
        {"last": chicago(2026, 12, 2), "days": days, "per_day": per_day},
    )


@pytest.mark.parametrize("names", [100, 6_000], ids=["control-100", "6000"])
async def test_an_export_of_many_names_does_not_hide_a_repo_s_sessions(
    client: httpx.AsyncClient, db: AsyncSession, names: int
) -> None:
    """A session has no spend of its own, so it is among a crowded day's smallest rows."""
    await insert(
        db,
        cost(chicago(2026, 12, 2), 50.0, repo="luxpm", model=OPUS),
        *(metric(SESSIONS, chicago(2026, 12, 2), 1, repo="luxpm") for _ in range(7)),
    )
    await _many(db, 1, names)
    html = await _page(client, range="7d", repo="luxpm")
    assert _card(html, "spend").startswith("$50.00")
    sessions = _card(html, "sessions")
    assert sessions.startswith("7 "), sessions


# ── 8. What one URL or one export costs ──────────────────────────────────────────────────────


@pytest.mark.parametrize("letter", ["x", "\U0001f600"], ids=["control-ascii", "emoji"])
async def test_a_page_of_filters_is_bounded_in_bytes(
    client: httpx.AsyncClient, db: AsyncSession, letter: str
) -> None:
    await insert(db, cost(chicago(2026, 12, 2), 1.0, repo="luxpm", model=OPUS))
    dimensions = ("repo", "host", "model", "skill", "mcp", "effort", "source", "user")
    params = [("range", "all"), ("measure", "tokens")] + [
        (d, f"{n:02}" + letter * 10) for d in dimensions for n in range(20)
    ]
    r = await client.get("/trends", params=params)
    assert r.status_code == 200
    assert len(str(r.request.url)) < 60_000
    assert len(r.content) < 5_000_000, f"{len(r.content):,} bytes"


@pytest.mark.parametrize("who", ["page", "displays"])
async def test_the_figures_are_added_up_off_the_event_loop(
    client: httpx.AsyncClient,
    db: AsyncSession,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    who: str,
) -> None:
    """A crowded range takes seconds to add up, meanwhile the app answers. Ten displays that ask
    for one view at once share the adding up."""
    await insert(db, cost(chicago(2026, 12, 2), 3.0, repo="luxpm", model=OPUS))
    monkeypatch.setattr(api_trends, "_HELD", {})
    ran_on = []
    whole = history.filter_values

    def filter_values(
        facts: HistoryFacts,
        period: history.Period,
        filters: history.Filters,
        dimensions: Iterable[HistoryDimension],
    ) -> dict[HistoryDimension, list[str]]:
        ran_on.append(threading.get_ident())
        return whole(facts, period, filters, dimensions)

    monkeypatch.setattr(history, "filter_values", filter_values)
    if who == "page":
        assert _card(await _page(client, range="7d"), "spend").startswith("$3.00")
    else:
        choice = HistoryChoice(range=RangePreset.D7)
        ask = api_trends.UsageTrendsCoreService.trends
        answers = await asyncio.gather(*(ask(choice, clock.now) for _ in range(10)))
        assert all(a.cards.spend.value == 3.0 for a in answers)
        assert len(ran_on) == 1
    assert ran_on and threading.get_ident() not in ran_on


@pytest.mark.parametrize("letter", ["x", "\U0001f600"], ids=["control-ascii", "emoji"])
async def test_one_long_value_per_filter_is_bounded_in_bytes(
    client: httpx.AsyncClient, db: AsyncSession, letter: str
) -> None:
    """Each dimension's first value is never dropped, however long it is written."""
    await insert(db, cost(chicago(2026, 12, 2), 1.0, repo="luxpm", model=OPUS))
    dimensions = ("repo", "host", "model", "skill", "mcp", "effort", "source", "user")
    params = [("range", "all"), ("measure", "tokens")]
    params += [(d, letter * 200) for d in dimensions]
    r = await client.get("/trends", params=params)
    assert r.status_code == 200
    assert len(r.content) < 5_000_000, f"{len(r.content):,} bytes"


# ── 9. A failed read just after midnight ─────────────────────────────────────────────────────


@pytest.mark.parametrize("report", [False, True], ids=["control", "report-between"])
async def test_today_stays_held_when_a_view_of_yesterday_was_read(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, report: bool
) -> None:
    """At 00:05 yesterday has not settled. A view ending yesterday, then the store goes down."""
    now = chicago(2026, 12, 3, 0) + timedelta(minutes=5)
    await insert(db, cost(now - timedelta(minutes=2), 5.0, model=OPUS))
    service = history.HistoryCoreService()
    whole = history.Period(first=date(2026, 12, 2), last=date(2026, 12, 3))
    held = await service.facts(whole, now)
    assert history.totals(held, whole, {}).usd == 5.0
    if report:
        yesterday = history.Period(first=date(2026, 12, 2), last=date(2026, 12, 2))
        await service.facts(yesterday, now + timedelta(seconds=61))

    async def down(*_: object) -> list[object]:
        raise TimeoutError

    monkeypatch.setattr(history.store, "query", down)
    after = await service.facts(whole, now + timedelta(seconds=130))
    assert after.stale and history.totals(after, whole, {}).usd == 5.0


# ── 10. A point stamped ahead of now ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("ahead", [-10, 10], ids=["control-past", "10-min-ahead"])
async def test_a_point_ahead_of_now_counts_once_its_time_has_come(
    db: AsyncSession, ahead: int
) -> None:
    """A machine whose clock runs fast: the history stops at now, as Today does, and loses none."""
    noon = chicago(2026, 12, 3)
    await insert(db, cost(noon + timedelta(minutes=ahead), 5.0, model=OPUS))
    service = history.HistoryCoreService()
    period = history.Period(first=date(2026, 12, 3), last=date(2026, 12, 3))

    async def spent(now: datetime) -> tuple[float | None, float]:
        facts = await service.facts(period, now)
        grid = await service.hourly(period, {}, now)
        return history.totals(facts, period, {}).usd, sum(
            c.usd or 0 for c in grid.cells
        )

    first = 5.0 if ahead < 0 else 0.0
    assert await spent(noon) == (first, first)
    assert await spent(noon + timedelta(minutes=16)) == (5.0, 5.0)
    assert await spent(noon + timedelta(days=1)) == (5.0, 5.0)  # the day settled
