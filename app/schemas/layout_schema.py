"""Layout DTOs: what every page's shell shows beside its links."""

from pydantic import BaseModel


class BuildStamp(BaseModel):
    """The running build, as the gear menu's foot names it: the version, and the commit and the
    build time (`2026-12-08 08:26 UTC`) when the image set them."""

    version: str
    commit: str | None
    built: str | None
