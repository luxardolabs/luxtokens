"""User model: the admin who signs in to /admin/ (ported from luxcapital app/models/user_model.py)."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, String, event, false, func, true
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base_model import Base


class User(Base):
    """Local user for authentication. Single-user admin: the first account is created once, on
    an empty table (INITIAL_ADMIN_* or /setup, app/cli.py); after that the database is
    authoritative (FLEET-ADMIN-BOOTSTRAP-STANDARD)."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    username: Mapped[str] = mapped_column(String(150), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # Set by the first-boot seed and the recovery CLI; login sends the user to the change form
    # until they choose their own password (FLEET-ADMIN-BOOTSTRAP-STANDARD).
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # Logout sets it to now; a session token issued before it is refused (FLEET-AUTH-SESSION-
    # STANDARD §2.1). NULL: nothing revoked yet.
    sessions_valid_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # A password set (a change, a recovery reset) sets it to now: a device cookie (the sign-in
    # throttle's trusted browser) issued before it no longer counts. A logout leaves it, so the
    # browser stays trusted. NULL: nothing revoked yet.
    devices_valid_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


@event.listens_for(User.password_hash, "set", propagate=True)
def _new_password_ends_older_sessions(
    target: User, value: str, oldvalue: object, initiator: object
) -> None:
    """Any new password (a change, a recovery reset) ends every session issued before it,
    so a stolen cookie does not survive the owner's recovery (FLEET-AUTH-SESSION-STANDARD
    §2.5). A row being built for the first time has no sessions to end."""
    if target.id is not None:
        target.sessions_valid_after = datetime.now(UTC)
