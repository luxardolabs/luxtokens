"""Layout view service: what every page's shell shows beside the registry's links
(navigation_view_service.py): the signed-in admin's name, the top bar's pages with Admin marked on all of
its own, the admin's tabs on those pages, and the running build.
"""

from dataclasses import replace

from starlette.requests import Request

from app.schemas.layout_schema import BuildStamp
from app.services.views.navigation_view_service import (
    Navigation,
    NavigationViewService,
    NavItem,
)


class LayoutViewService:
    def __init__(self, request: Request) -> None:
        self.request = request
        self.registry = NavigationViewService(request).get_navigation()

    @staticmethod
    def build_stamp(version: str, commit: str, timestamp: str) -> BuildStamp:
        """The running build from the image's BUILD_* values; "unknown" (unset) leaves a part out,
        and the build time (ISO 8601 UTC) is shown to the minute."""
        known = {"", "unknown"}
        return BuildStamp(
            version=version,
            commit=None if commit in known else commit,
            built=None
            if timestamp in known
            else f"{timestamp[:10]} {timestamp[11:16]} UTC",
        )

    def username(self) -> str | None:
        """The signed-in admin's name; none on a page shown signed out."""
        name: str | None = getattr(self.request.state, "session_login", None)
        return name

    def admin_tabs(self) -> tuple[NavItem, ...]:
        """The admin's tabs when the page is one of theirs; none on every other page."""
        tabs = self.registry.groups["admin"]
        return tabs if any(tab.active for tab in tabs) else ()

    def navigation(self) -> Navigation:
        """The registry's links, with Admin marked in the top bar on every page that draws its
        tabs: the password's too, whose path is not beneath Admin's."""
        if not self.admin_tabs():
            return self.registry
        home = self.registry.groups["admin"][0].url
        pages = tuple(
            replace(page, active=page.url == home)
            for page in self.registry.groups["main"]
        )
        return replace(self.registry, groups={**self.registry.groups, "main": pages})


def layout_context(request: Request) -> dict[str, object]:
    """The templates' context processor, after the registry's own: `navigation`, `username` and
    `admin_tabs`, for every render."""
    layout = LayoutViewService(request)
    return {
        "navigation": layout.navigation(),
        "username": layout.username(),
        "admin_tabs": layout.admin_tabs(),
    }
