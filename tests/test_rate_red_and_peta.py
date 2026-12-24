"""The "/h now" rate covers a whole hour, the 850k red matches the figure shown beside it, and
compact keeps four characters at its top unit. Each case has a control."""

from datetime import timedelta

import pytest

from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from app.services.views.dashboard_view_service import context_hot
from app.web.template_filters import compact, ktokens
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader


async def test_the_rate_is_the_last_hour_as_the_store_sums_it(
    reader: FakeReader,
) -> None:
    """The rate is the store's sum over [now - 1h, now), never the chart's newest twelve 5-minute
    buckets (the newest is partial, so they cover 55-60 minutes)."""
    seed(reader)
    hour_ago = NOW - timedelta(hours=1)
    reader.answer(
        core.Q_TOTAL, lambda p: [{"_value": 142.88 if p["start"] == hour_ago else 12.5}]
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert snap.rate_hour == 142.88
    assert snap.spend.today == 12.5  # control: the windows are unchanged
    assert any(
        p["start"] == hour_ago and p["stop"] == NOW
        for p in reader.params_of(core.Q_TOTAL)
    )


@pytest.mark.parametrize(
    "tokens",
    [850_000, 849_999, 849_950, 849_949],
    ids=["control-850000", "849999", "849950", "control-849949"],
)
def test_the_red_matches_the_figure_beside_it(tokens: int) -> None:
    """A context shown as 850.0k or more is drawn red; one shown below it is not."""
    shown = ktokens(tokens)
    assert context_hot(tokens) == (
        float(shown.rstrip("k").replace(",", "")) >= 850.0
    ), shown


@pytest.mark.parametrize(
    ("value", "shown"),
    [(999_400 * 10**9, "999T"), (999_960 * 10**9, "1.0P"), (10**15, "1.0P")],
    ids=["control-999.4T", "999.96T", "MAX_COUNT"],
)
def test_compact_top_unit_keeps_four_characters(value: int, shown: str) -> None:
    """At most four characters up to MAX_COUNT."""
    assert compact(value) == shown
