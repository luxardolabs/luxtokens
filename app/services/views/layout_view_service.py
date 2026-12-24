"""Layout view service: the links every page's shell renders (luxcapital's
app/services/views/layout_view_service.py): the pages in the top bar, the admin section's tabs,
and the signed-in admin's sign-out.

Wired as the templates' context processor (`layout_context`), so `layouts/base.html` gets finished
paths, resolved by route name, on every render without each page's view repeating them. Adding,
removing or reordering a page or a tab is an edit to `_NAV` or `_ADMIN_TABS` here.
"""

from starlette.requests import Request

from app.core.config import settings
from app.models.enum_model import Page
from app.schemas.layout_schema import BuildStamp, LayoutUrls, NavLink

# A link: its label, its route's name, and the route names of other pages it covers.
Entry = tuple[str, str, tuple[str, ...]]

# The top bar's pages, in order.
_NAV: dict[Page, Entry] = {
    Page.TODAY: ("Today", "web.dashboard", ()),
    Page.TRENDS: ("Trends", "web.trends", ()),
    Page.BREAKDOWNS: ("Breakdowns", "web.breakdowns", ()),
    Page.REPORT: ("Report", "web.report.current", ()),
    Page.INSIGHTS: ("Insights", "web.insights", ()),
    Page.ADMIN: ("Admin", "admin.index", ("account.password",)),
}

# The admin section's tabs, in order. A display's own page (/admin/devices/<id>) is under
# Displays.
_ADMIN_TABS: tuple[Entry, ...] = (
    ("Displays", "admin.index", ()),
    ("Playlists", "admin.playlists", ()),
    ("USB", "admin.install", ()),
    ("Claim", "admin.devices.claim", ()),
    ("Firmware", "admin.firmware", ()),
    ("Database", "admin.database", ()),
    ("Components", "admin.components", ()),
    ("Password", "account.password", ()),
)

# Tabs of developer pages: shown on every environment but production.
_DEV_TABS = frozenset({"admin.components"})


def dev_pages_shown() -> bool:
    """The developer pages (the component catalogue) exist here: anywhere but production."""
    return settings.environment != "production"


# The path under which a display's own page lives, marked as Displays.
_DISPLAY_PAGES = "/admin/devices/"


def _under(current: str, target: str) -> bool:
    """`current` is `target` or a page beneath it; the home page only itself."""
    if target == "/":
        return current == "/"
    return current == target or current.startswith(target.rstrip("/") + "/")


def _depth(current: str, paths: tuple[str, ...]) -> int:
    """How closely the nearest of `paths` holds `current`: its length, 0 for none."""
    return max((len(p) for p in paths if _under(current, p)), default=0)


class LayoutViewService:
    def __init__(self, request: Request) -> None:
        self.request = request

    def _links(
        self, entries: tuple[Entry, ...], extra: dict[str, tuple[str, ...]]
    ) -> list[NavLink]:
        """One link per entry; the one whose paths hold the current page most closely is
        active (Claim, /admin/devices/claim, over Displays' /admin/devices/)."""
        path = self.request.app.url_path_for
        current = self.request.url.path
        urls = [str(path(route)) for _, route, _ in entries]
        reach = [
            (url, *(str(path(r)) for r in also), *extra.get(route, ()))
            for url, (_, route, also) in zip(urls, entries, strict=True)
        ]
        depths = [_depth(current, paths) for paths in reach]
        best = max(depths, default=0)
        return [
            NavLink(label=label, url=url, active=best > 0 and depth == best)
            for (label, _, _), url, depth in zip(entries, urls, depths, strict=True)
        ]

    def get_layout_urls(self) -> LayoutUrls:
        """The shell's links for this request, each resolved from its route name."""
        nav = self._links(tuple(_NAV.values()), {})
        page = next((p for p, link in zip(_NAV, nav, strict=True) if link.active), None)
        return LayoutUrls(
            home=str(self.request.app.url_path_for("web.dashboard")),
            nav=nav,
            # The admin section's pages carry its tabs; no other page has a tab row.
            tabs=(
                self._links(
                    tuple(
                        tab
                        for tab in _ADMIN_TABS
                        if dev_pages_shown() or tab[1] not in _DEV_TABS
                    ),
                    {"admin.index": (_DISPLAY_PAGES,)},
                )
                if page is Page.ADMIN
                else []
            ),
            username=getattr(self.request.state, "session_login", None),
            logout=str(self.request.app.url_path_for("auth.logout")),
            releases=str(self.request.app.url_path_for("releases.notes")),
            docs=str(self.request.app.url_path_for("docs.index")),
        )


def build_stamp(version: str, commit: str, timestamp: str) -> BuildStamp:
    """The running build from the image's BUILD_* values; "unknown" (unset) leaves a part out, and
    the build time (ISO 8601 UTC) is shown to the minute."""
    known = {"", "unknown"}
    return BuildStamp(
        version=version,
        commit=None if commit in known else commit,
        built=None
        if timestamp in known
        else f"{timestamp[:10]} {timestamp[11:16]} UTC",
    )


def layout_context(request: Request) -> dict[str, LayoutUrls]:
    """The templates' context processor: `layout`, for every render."""
    return {"layout": LayoutViewService(request).get_layout_urls()}
