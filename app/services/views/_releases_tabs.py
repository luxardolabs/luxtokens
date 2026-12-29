"""The Releases page's tabs and a version's URL (bb-boutique's releases_tabs and version_url,
app/services/boutique/views/release_notes_view_service.py): Release notes and Change log, one
page, each a URL of its own, the version a `?v=` query parameter."""

from urllib.parse import urlencode

from starlette.requests import Request

from app.services.views.navigation_view_service import NavItem

NOTES = "releases.notes"
CHANGES = "releases.changes"


def releases_tabs(
    request: Request, active: str, version: str | None = None
) -> list[NavItem]:
    """The Releases page's two tabs, `active` (a route name) marked, each on `version` when one
    was chosen: flipping tabs keeps the release shown (a version the other tab lacks opens its
    newest under a not-found notice)."""

    def url(route: str) -> str:
        if version:
            return version_url(request, route, version)
        return str(request.app.url_path_for(route))

    return [
        NavItem(label="Release notes", url=url(NOTES), active=active == NOTES),
        NavItem(label="Change log", url=url(CHANGES), active=active == CHANGES),
    ]


def version_url(request: Request, route_name: str, version: str) -> str:
    """The canonical URL of one version on a Releases tab."""
    return f"{request.app.url_path_for(route_name)}?{urlencode({'v': version})}"


def neighbours(versions: list[str], shown: str | None) -> tuple[str | None, str | None]:
    """The versions either side of `shown` in `versions` (newest first): (older, newer), each
    None at its end of the list or when nothing is shown."""
    if shown is None or shown not in versions:
        return None, None
    at = versions.index(shown)
    older = versions[at + 1] if at + 1 < len(versions) else None
    newer = versions[at - 1] if at > 0 else None
    return older, newer
