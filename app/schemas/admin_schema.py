"""What the admin's view service hands its router: a page to render or a redirect."""

from typing import Any

from pydantic import BaseModel


class ClaimPage(BaseModel):
    """What a claim step renders, and its status code."""

    context: dict[str, Any]
    status_code: int = 200


class ClaimDone(BaseModel):
    """A claimed display: where the browser goes next."""

    location: str


class DevicePageView(BaseModel):
    """What a display's settings page renders after a refused change, and its status code."""

    context: dict[str, Any]
    status_code: int = 200


class DeviceDone(BaseModel):
    """A change made on a display's settings page: where the browser goes next."""

    location: str
