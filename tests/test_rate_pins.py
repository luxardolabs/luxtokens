"""The "/h now" rate and the 850k red at their edges: a dirty last hour shows the rate as –,
an empty one as $0.00, and the red agrees with its figure for every count from 840,000 to
860,000. Each case has a control."""

from datetime import timedelta

from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from app.services.views.dashboard_view_service import context_hot, spend_chart
from app.web.template_filters import ktokens, usd
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader


async def test_a_dirty_last_hour_blanks_only_the_rate(reader: FakeReader) -> None:
    """A NaN summed into the last hour is "–/h"; today, summed apart, stays a figure."""
    seed(reader)
    hour_ago = NOW - timedelta(hours=1)
    reader.answer(
        core.Q_TOTAL,
        lambda p: [{"_value": float("nan") if p["start"] == hour_ago else 12.5}],
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert usd(spend_chart(snap.spark, snap.rate_hour).rate_per_hour) == "–"
    assert usd(snap.spend.today) == "$12.50"  # control


async def test_an_empty_last_hour_is_a_clean_zero(reader: FakeReader) -> None:
    """No point in the last hour is $0.00/h, never –."""
    seed(reader)
    hour_ago = NOW - timedelta(hours=1)
    reader.answer(
        core.Q_TOTAL, lambda p: [] if p["start"] == hour_ago else [{"_value": 3.0}]
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert usd(snap.rate_hour) == "$0.00"
    assert usd(snap.spend.today) == "$3.00"  # control


def test_the_red_agrees_with_every_figure_around_850k() -> None:
    """Every count from 840,000 to 860,000: red exactly when its figure reads 850.0k or more."""
    wrong = [
        t
        for t in range(840_000, 860_001)
        if context_hot(t) != (float(ktokens(t).rstrip("k").replace(",", "")) >= 850.0)
    ]
    assert wrong == []
    assert context_hot(849_950)  # control: shown as 850.0k
    assert not context_hot(849_949)  # control: shown as 849.9k
