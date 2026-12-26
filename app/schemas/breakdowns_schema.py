"""The breakdowns and the monthly report as typed DTOs: the figures per value of one dimension (or
pair of values of two) over a period against the period before, the requests counted per day, and
one calendar month's report. Transport-agnostic: the pages label and draw them."""

from collections.abc import Mapping
from datetime import date, datetime
from typing import NamedTuple

from pydantic import BaseModel

from app.models.enum_model import Coverage, HistoryDimension
from app.schemas.history_schema import BreakdownLine, Measures, Names, Period


class RequestFact(BaseModel):
    """The API requests of one day for one combination of host, repo, model, query
    source, user, effort, skill and MCP server (`tags`, in HistoryDimension's order, as a
    DayFact's; a missing tag is NONE_LABEL)."""

    day: date
    tags: tuple[str, ...]
    n: int


class RequestCounts(NamedTuple):
    """The requests counted over a span of days, and when they were read (`stale`: the rollup
    could not be read just now, and these are an earlier read's). `names`: the tag values each
    crowded day keeps, as HistoryFacts has them."""

    facts: list[RequestFact]
    read_at: datetime
    stale: bool
    names: Mapping[date, Names] = {}


class BreakdownRow(BaseModel):
    """One value of the breakdown's dimension (with `then`, one pair of values): its figures over
    the period and the period before (None: the data does not cover all of it) and its requests
    (None: not counted for this split, or not readable)."""

    value: str
    then: str | None = None
    measures: Measures
    previous: Measures | None
    requests: int | None
    previous_requests: int | None


class ReportFigures(BaseModel):
    """A calendar month's report: its days (to today in the current month), how much of them the
    data covers, its totals and requests against the month before (None: not all covered), what
    caching saved at least, the largest repos, models and hosts, its days' figures, and when
    the figures were read (`stale`: some, the requests among them, are an earlier read's).
    `requests` is None when they could not be read at all."""

    month: date
    period: Period
    coverage: Coverage
    totals: Measures
    previous: Period
    previous_totals: Measures | None
    requests: int | None
    previous_requests: int | None
    saved: float | None
    previous_saved: float | None
    top: dict[HistoryDimension, list[BreakdownLine]]
    days: dict[date, Measures]
    read_at: datetime
    stale: bool
