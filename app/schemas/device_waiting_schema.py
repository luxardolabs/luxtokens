"""An unclaimed display, as the choice of which to drop when too many wait sees it."""

import uuid
from datetime import datetime
from typing import NamedTuple


class WaitingDisplay(NamedTuple):
    """Its row, the address its registration came from, when it last asked and when it came."""

    id: uuid.UUID
    address: str | None
    asked_at: datetime
    since: datetime
