"""The firmware the server offers its displays, read from FIRMWARE_DIR (docs/API.md, "Firmware")."""

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.models.enum_model import DeviceStatus, HardwareModel, UpdateState


class FirmwareRelease(BaseModel):
    """One build in the firmware folder: <model>/<version>/firmware.ota.bin (what a display
    updates to over WiFi) and, when the build has one, firmware.factory.bin (a USB flash)."""

    hardware_model: HardwareModel
    # The build string the display reports as firmware_version (version.txt).
    version: str
    ota_md5: str
    ota_bytes: int
    factory_bytes: int | None
    built_at: datetime


class DisplayFirmware(BaseModel):
    """A display on the firmware page: what it runs and what the server would send it."""

    id: uuid.UUID
    name: str | None
    mac_address: str
    status: DeviceStatus
    firmware_version: str | None
    state: UpdateState
