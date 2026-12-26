"""The admin's Database page: its key figures (size on disk first, what the last days added,
connections and schema), what each recent day added in bytes on disk (a chart) and rows, each
table's size, rows and compression, and the TimescaleDB jobs and how their runs went."""

import calendar
from datetime import timedelta
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import JobRunStatus, StoreJob
from app.schemas.database_schema import DayRows, JobHealth, TableHealth
from app.schemas.history_schema import Series
from app.schemas.trends_schema import BarChart
from app.services.core.database_core_service import GROWTH_DAYS, DatabaseCoreService
from app.services.core.trends_core_service import day_label
from app.services.core.usage_core_service import utc_now
from app.services.views.chart_view_service import ChartViewService, Column

UNITS = ("B", "KB", "MB", "GB", "TB")
JOB_KINDS = {
    StoreJob.COMPRESSION: "compression",
    StoreJob.RETENTION: "retention",
    StoreJob.REFRESH: "rollup refresh",
}


def size(n: int | float | None) -> str:
    """Bytes in the largest unit that keeps them at 1 or more: 3.4 GB, 812.0 MB, 0 B."""
    if n is None:
        return "–"
    value = float(n)
    for unit in UNITS:
        if value < 1024 or unit == UNITS[-1]:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} B"


def every(span: timedelta | None) -> str:
    """A schedule interval in its largest whole unit: 1 d, 12 h, 30 min."""
    if span is None:
        return "–"
    seconds = int(span.total_seconds())
    for unit, length in (("d", 86400), ("h", 3600), ("min", 60)):
        if seconds >= length and seconds % length == 0:
            return f"{seconds // length} {unit}"
    return f"{seconds} s"


def _table(t: TableHealth) -> dict[str, Any]:
    ratio = (
        f"{t.before_bytes / t.after_bytes:.1f}×"
        if t.before_bytes and t.after_bytes
        else "–"
    )
    return {
        "name": t.name,
        "size": size(t.size_bytes),
        "rows": t.rows,
        "chunks": t.chunks,
        "compressed": f"{t.compressed_chunks} of {t.chunks}",
        "ratio": ratio,
        "first_chunk": t.first_chunk,
        "newest": t.newest,
    }


def _job(j: JobHealth) -> dict[str, Any]:
    return {
        "kind": JOB_KINDS[j.kind],
        "table": j.table,
        "every": every(j.every),
        "status": "not run yet"
        if j.last_status is None
        else j.last_status.value.lower(),
        "failed": j.last_status is JobRunStatus.FAILED,
        "last_success": j.last_success,
        "next_start": j.next_start,
        "failures": j.failures,
    }


# The growth chart's two parts, bottom first, in the pack's series colours.
GROWTH_SERIES = (
    Series("metric_bytes", "metric points", "seg-1"),
    Series("event_bytes", "events", "seg-3"),
)


def growth_chart(days: list[DayRows]) -> BarChart:
    """Bytes on disk each day added, oldest day on the left, today's bar marked as still going."""
    ordered = sorted(days, key=lambda d: d.day)
    last = ordered[-1].day if ordered else None
    columns = [
        Column(
            label=day_label(d.day),
            title=f"{calendar.day_abbr[d.day.weekday()]} {day_label(d.day)}",
            values={"metric_bytes": d.metric_bytes, "event_bytes": d.event_bytes},
            partial=d.day == last,
        )
        for d in ordered
    ]
    return ChartViewService.bar_chart(columns, GROWTH_SERIES, "bytes")


def _figures(
    size_bytes: int, days: list[DayRows], connections: int, max_connections: int
) -> list[dict[str, str]]:
    """The page's key figures, size on disk first (docs/DESIGN.md §11, §12)."""
    added = sum(d.metric_bytes + d.event_bytes for d in days)
    # Today is still going: the average is over the settled days.
    settled = sorted(days, key=lambda d: d.day)[:-1]
    per_day = (
        sum(d.metric_bytes + d.event_bytes for d in settled) / len(settled)
        if settled
        else 0
    )
    return [
        {"title": "Size on disk", "value": size(size_bytes), "icon": "circle-stack"},
        {
            "title": f"Added, {len(days)} days",
            "value": size(added),
            "icon": "arrow-trending-up",
        },
        {"title": "Per day", "value": size(per_day), "icon": "calendar-days"},
        {
            "title": "Connections",
            "value": f"{connections} of {max_connections}",
            "icon": "signal",
        },
    ]


class DatabaseViewService:
    @staticmethod
    async def page_context(request: Request, db: AsyncSession) -> dict[str, Any]:
        health = await DatabaseCoreService(db).health(utc_now())
        revision = health.revision or "–"
        return {
            "figures": _figures(
                health.size_bytes,
                health.days,
                health.connections,
                health.max_connections,
            ),
            "revision": revision,
            "rollup_missing": health.rollup_missing,
            "tables": [_table(t) for t in health.tables],
            "jobs": [_job(j) for j in health.jobs],
            "days": health.days,
            "growth": growth_chart(health.days),
            "growth_days": GROWTH_DAYS,
        }
