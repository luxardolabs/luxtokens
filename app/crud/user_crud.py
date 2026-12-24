"""User CRUD operations."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user_model import User


class CRUDUser:
    """CRUD for User model — single-user authentication."""

    async def get_active(self, db: AsyncSession, user_id: UUID) -> User | None:
        result = await db.execute(
            select(User).where(User.id == user_id, User.is_active.is_(True))
        )
        return result.scalars().first()

    async def revoke_sessions(
        self, db: AsyncSession, user_id: UUID, valid_after: datetime
    ) -> None:
        """Refuse every session token this user was issued before ``valid_after``."""
        await db.execute(
            update(User)
            .where(User.id == user_id)
            .values(sessions_valid_after=valid_after)
        )


user_crud = CRUDUser()
