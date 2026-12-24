"""A page fragment opened as a whole page goes to its page.

A fragment route (Today's `/panel`, the Releases tabs' `.../content`) answers htmx with a piece of a
page. A browser that opens one as a document gets the piece with no layout: after a session ends
mid-poll, the session gate sends htmx to sign in with the fragment's path as `next_path`, and
signing in then opens that path as a page. So a document request for a fragment (the browser's
`Sec-Fetch-Dest: document`, no `HX-Request`) is sent to the page it belongs to, with its query,
through the safe-redirect helper.
"""

from starlette.requests import Request
from starlette.responses import RedirectResponse

from app.core.safe_redirect import safe_redirect_target


def page_for_document(request: Request, page_route: str) -> RedirectResponse | None:
    """A 303 to `page_route` (its query kept) when the browser opened this fragment as a document;
    None for htmx and every other caller."""
    if "hx-request" in request.headers:
        return None
    if request.headers.get("sec-fetch-dest", "").lower() != "document":
        return None
    page = str(request.app.url_path_for(page_route))
    query = request.url.query
    target = safe_redirect_target(f"{page}?{query}" if query else page, default=page)
    return RedirectResponse(target, status_code=303)
