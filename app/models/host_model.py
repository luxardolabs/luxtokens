"""The servers whose processor and memory the pages draw (METRIC_HOSTS): which are pinned to Today."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Text, false, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base_model import Base


class MetricHost(Base):
    """One server and its pin. A pinned server is drawn on Today and served to the displays; one
    with no row, as a server added to METRIC_HOSTS has none, is not pinned. A server taken out of
    METRIC_HOSTS keeps its row, so its pin is there when it comes back."""

    __tablename__ = "metric_host"

    # The Telegraf `host` tag, as METRIC_HOSTS spells it.
    host: Mapped[str] = mapped_column(Text, primary_key=True)
    pinned: Mapped[bool] = mapped_column(Boolean, server_default=false())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
