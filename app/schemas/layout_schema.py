"""Layout DTOs: the links every page's shell renders, as finished paths (luxcapital's
app/schemas/layout_schema.py)."""

from pydantic import BaseModel


class NavLink(BaseModel):
    """One link of the top bar or of a section's tabs; `active` marks the page it leads to."""

    label: str
    url: str
    active: bool


class LayoutUrls(BaseModel):
    """The shell's links for one request: the pages, the current section's tabs (none outside
    a section that has them), the signed-in admin's name and sign-out, and the Releases and Docs
    pages (linked from the gear menu's foot, not the top bar)."""

    home: str
    nav: list[NavLink]
    tabs: list[NavLink]
    username: str | None
    logout: str
    releases: str
    docs: str


class BuildStamp(BaseModel):
    """The running build, as the gear menu's foot names it: the version, and the commit and the
    build time (`2026-12-08 08:26 UTC`) when the image set them."""

    version: str
    commit: str | None
    built: str | None
