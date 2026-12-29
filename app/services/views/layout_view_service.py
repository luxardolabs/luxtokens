"""Layout view service: what every page's shell shows beside the registry's links
(navigation_view_service.py): the signed-in admin's name, the admin's tabs on the admin's pages,
and the running build.
"""

from starlette.requests import Request

from app.schemas.layout_schema import BuildStamp
from app.services.views.navigation_view_service import NavigationViewService, NavItem


class LayoutViewService:
    def __init__(self, request: Request) -> None:
        self.request = request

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
        tabs = NavigationViewService(self.request).get_navigation().groups["admin"]
        return tabs if any(tab.active for tab in tabs) else ()


def layout_context(request: Request) -> dict[str, object]:
    """The templates' context processor: `username` and `admin_tabs`, for every render."""
    layout = LayoutViewService(request)
    return {"username": layout.username(), "admin_tabs": layout.admin_tabs()}
