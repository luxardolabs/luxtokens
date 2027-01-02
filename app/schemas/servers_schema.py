"""The Servers page: a row per server, and the full charts of the one that is open."""

from datetime import datetime

from pydantic import BaseModel

from app.schemas.breakdowns_view_schema import SortHead
from app.schemas.dashboard_schema import HostPanel
from app.schemas.trends_schema import LinkOption


class FormField(BaseModel):
    """One hidden field of the search form: a choice of the view the search keeps."""

    name: str
    value: str


class ServerRow(BaseModel):
    """One server as the page lists it."""

    # Its `host` as METRIC_HOSTS spells it (what the pin button sends), and how the page names it.
    host: str
    name: str
    # Its place in METRIC_HOSTS, which its elements' ids carry.
    place: int
    cpu: str
    mem: str
    # Processor in use over the span: a polyline per unbroken run of points.
    trend: list[str]
    spend_today: float | None  # None: unknown; shown as –
    # A word in place of when it last reported ("now"); empty, `last_at` says it.
    seen: str
    last_at: datetime | None
    pinned: bool
    # Opens its charts, or closes them while they are open.
    open_url: str
    # Its full charts, while it is open.
    charts: HostPanel | None = None


class ServersView(BaseModel):
    """The whole page. Not `available`: no usage read has succeeded yet, and it holds no rows."""

    available: bool = True
    refresh_url: str
    page_url: str
    read_at: datetime | None = None
    stale: bool = False
    query: str = ""
    kept: list[FormField] = []
    span: str
    span_options: list[LinkOption] = []
    heads: list[SortHead] = []
    rows: list[ServerRow] = []
    pinned: int = 0
    total: int = 0
    # Where a pin button posts.
    pin_url: str = ""
