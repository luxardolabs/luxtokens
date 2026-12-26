"""What the admin pages' addresses name: an id, a model or a build. One that is none of its kind
names nothing, so it is not found, as an unknown one is."""

import uuid

from fastapi import HTTPException, status

from app.models.enum_model import HardwareModel
from app.services.core.firmware_core_service import VERSION_PATTERN


class PageAddressViewService:
    """Reads the parts of a page's address, before its route runs."""

    @staticmethod
    def named_id(value: str) -> uuid.UUID:
        """The id an address names; not found when it is no id."""
        try:
            return uuid.UUID(value)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from None

    @staticmethod
    def named_model(value: str) -> HardwareModel:
        """The model an install file's address names; an unknown one is not found."""
        try:
            return HardwareModel(value)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from None

    @staticmethod
    def named_version(value: str) -> str:
        """The build an install file's address names; what no build is called is not found."""
        if VERSION_PATTERN.fullmatch(value) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return value
