"""The Servers page: every server of METRIC_HOSTS, from the board Today renders from, with the pins
that choose which ones Today and the displays show."""

from collections import Counter
from collections.abc import Callable
from datetime import datetime
from typing import NamedTuple
from urllib.parse import urlencode

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.enum_model import BreakdownDimension, HostSort, HostSpan, ServerSort
from app.schemas.breakdowns_view_schema import SortHead
from app.schemas.servers_schema import FormField, ServerRow, ServersView
from app.schemas.trends_schema import LinkOption
from app.schemas.usage_schema import HostMetrics, UsageSnapshot
from app.services.core.host_pins_core_service import (
    HostPinsCoreService,
    UnknownHostError,
)
from app.services.core.usage_core_service import (
    MAX_USD,
    UsageUnavailableError,
    bounded_sum,
    fresh_since,
    usage_core_service,
)
from app.services.core.usage_order_core_service import host_names, sorted_hosts
from app.services.views.dashboard_view_service import NO_DATA, host_panel, unbroken_runs

TREND_WIDTH = 100
TREND_HEIGHT = 24

HEADS = {
    ServerSort.NAME: "server",
    ServerSort.CPU: "processor",
    ServerSort.MEM: "memory",
    ServerSort.SPEND: "today",
    ServerSort.SEEN: "reported",
}


class ServersChoice(NamedTuple):
    """Everything the viewer chose: each link changes one and keeps the rest."""

    sort: ServerSort = ServerSort.NAME
    span: HostSpan = HostSpan.H6
    query: str = ""
    open: str = ""


DEFAULT = ServersChoice()


def _kept(choice: ServersChoice) -> dict[str, str]:
    """The choices that are not the page's own defaults, as its URL's parameters."""
    given = {
        "sort": choice.sort.value if choice.sort != DEFAULT.sort else "",
        "span": choice.span.value if choice.span != DEFAULT.span else "",
        "q": choice.query,
        "open": choice.open,
    }
    return {name: value for name, value in given.items() if value}


def _url(request: Request, route: str, choice: ServersChoice) -> str:
    path, query = request.url_for(route).path, _kept(choice)
    return f"{path}?{urlencode(query)}" if query else path


def _trend(metrics: HostMetrics, end: datetime, span: HostSpan) -> list[str]:
    """The processor in use over the span, as a polyline per unbroken run of points."""
    total: dict[datetime, float] = {}
    for band in metrics.cpu:
        for p in band.points:
            total[p.at] = total.get(p.at, 0.0) + p.value
    start = end - span.span

    def xy(at: datetime) -> str:
        x = (at - start).total_seconds() / span.span.total_seconds() * TREND_WIDTH
        percent = min(max(total[at], 0.0), 100.0)
        y = TREND_HEIGHT - 1 - percent / 100.0 * (TREND_HEIGHT - 2)
        return f"{min(max(x, 0.0), TREND_WIDTH):.1f},{y:.1f}"

    return [" ".join(map(xy, run)) for run in unbroken_runs(sorted(total), span)]


def _first(name: str) -> str:
    return name.split(".", 1)[0]


def _spend(
    snap: UsageSnapshot, stale: bool, servers: list[str]
) -> Callable[[str], float | None]:
    """Each server's spend today, summed over every name its usage came under: its own in any
    case, or its first label alone where the other carries the domain (`pi` is `pi.lan`, as
    host_names reads them). Nothing for one that sent no usage; unknown when the spend was not
    read, when a name could be more than one machine's, or when the server may be among those the
    read summed as one."""
    rows = [(r.label.casefold(), r.usd) for r in snap.breakdown if not r.merged]
    known = {h.casefold() for h in servers}
    machines = Counter(
        _first(n) for n in known | {label for label, _ in rows} if "." in n
    )
    amounts: dict[str, list[float | None]] = {}
    unsure: set[str] = set()
    for label, usd in rows:
        first = _first(label)
        alike = [
            h
            for h in known
            if _first(h) == first
            and ("." in h) != ("." in label)
            and not first.isdecimal()
        ]
        if label in known:
            amounts.setdefault(label, []).append(usd)
        elif alike and machines[first] > 1:
            unsure.update(alike)
        elif alike:
            amounts.setdefault(alike[0], []).append(usd)
    unknown = (stale and not snap.breakdown) or any(r.merged for r in snap.breakdown)

    def spent(host: str) -> float | None:
        name = host.casefold()
        if name in unsure:
            return None
        if name in amounts:
            return bounded_sum(amounts[name], MAX_USD)
        return None if unknown else 0.0

    return spent


def _ordered(
    hosts: list[HostMetrics],
    by: ServerSort,
    since: datetime,
    spend: Callable[[str], float | None],
) -> list[HostMetrics]:
    if by == ServerSort.CPU:
        return sorted_hosts(hosts, HostSort.CPU, since)
    if by == ServerSort.MEM:
        return sorted_hosts(hosts, HostSort.MEM, since)
    by_name = sorted_hosts(hosts, HostSort.NAME)
    if by == ServerSort.SPEND:

        def most(h: HostMetrics) -> tuple[bool, float]:
            usd = spend(h.host)
            return (usd is None, -(usd or 0.0))

        return sorted(by_name, key=most)
    if by == ServerSort.SEEN:

        def latest(h: HostMetrics) -> tuple[bool, bool, float]:
            """The ones that say "now" first, by name: each sends at its own second, and by that
            they would trade places at every refresh."""
            if h.reporting:
                return (False, False, 0.0)
            at = h.last_at
            return (True, at is None, -at.timestamp() if at else 0.0)

        return sorted(by_name, key=latest)
    return by_name


def _seen(metrics: HostMetrics, read: bool, span: HostSpan) -> str:
    if not read:
        return NO_DATA
    if metrics.reporting:
        return "now"
    return "" if metrics.last_at else f"over {span.value}"


class ServersViewService:
    """Builds the page, and stores a pin."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    @staticmethod
    async def page(request: Request, choice: ServersChoice) -> ServersView:
        refresh = _url(request, "web.servers", choice)
        page_url = request.url_for("web.servers").path
        kept = [
            FormField(name=name, value=value)
            for name, value in _kept(choice._replace(query="")).items()
        ]
        try:
            snap, stale = await usage_core_service.snapshot(
                BreakdownDimension.HOST, span=choice.span
            )
        except UsageUnavailableError:
            return ServersView(
                available=False,
                refresh_url=refresh,
                page_url=page_url,
                query=choice.query,
                kept=kept,
                span=choice.span.value,
            )
        pinned = await HostPinsCoreService.pinned()
        known = settings.metric_hosts
        names = host_names([*known, *(r.label for r in snap.breakdown if not r.merged)])
        read = {h.host: h for h in snap.hosts}
        spend = _spend(snap, stale, known)
        wanted = choice.query.casefold()
        shown = [
            read.get(h) or HostMetrics(host=h, reporting=False)
            for h in known
            if wanted in h.casefold()
        ]

        def row(metrics: HostMetrics) -> ServerRow:
            host = metrics.host
            is_open = host == choice.open
            charts = host_panel(metrics, snap.read_at, choice.span, names[host])
            return ServerRow(
                host=host,
                name=names[host],
                place=known.index(host),
                cpu=charts.cpu_label if host in read else NO_DATA,
                mem=charts.mem_label if host in read else NO_DATA,
                trend=_trend(metrics, snap.read_at, choice.span),
                spend_today=spend(host),
                seen=_seen(metrics, host in read, choice.span),
                last_at=metrics.last_at,
                pinned=host in pinned,
                open_url=_url(
                    request,
                    "web.servers",
                    choice._replace(open="" if is_open else host),
                ),
                charts=charts if is_open else None,
            )

        since = fresh_since(snap.read_at, choice.span)
        return ServersView(
            refresh_url=refresh,
            page_url=page_url,
            read_at=snap.read_at,
            stale=stale,
            query=choice.query,
            kept=kept,
            span=choice.span.value,
            span_options=[
                LinkOption(
                    label=s.value,
                    url=_url(request, "web.servers", choice._replace(span=s)),
                    active=s == choice.span,
                )
                for s in HostSpan
            ],
            heads=[
                SortHead(
                    label=label,
                    url=_url(request, "web.servers", choice._replace(sort=by)),
                    active=by == choice.sort,
                    num=by != ServerSort.NAME,
                )
                for by, label in HEADS.items()
            ],
            rows=[row(h) for h in _ordered(shown, choice.sort, since, spend)],
            pinned=sum(h in pinned for h in known),
            total=len(known),
            pin_url=_url(request, "web.servers.pin", choice),
        )

    async def pin(
        self, request: Request, choice: ServersChoice, host: str, pinned: bool
    ) -> str:
        """Pin or unpin the server; the page's address to go back to. Not found for a name
        METRIC_HOSTS does not hold."""
        try:
            await HostPinsCoreService(self.db).set_pinned(host, pinned)
        except UnknownHostError:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, detail="no such server"
            ) from None
        return _url(request, "web.servers", choice)
