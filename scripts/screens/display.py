"""`make screens`: a claimed display that has sent a report, so its own page (its tiles filled, the
battery tile with its power) is rendered at every width; with the argument `second`, another beside
it, so Admin lists them (with one alone it lands on that one's page). It
prints the display's id and its key, a line each: run.sh reads the display's own answers with them.
Runs only in the throwaway stack (scripts/screens/run.sh), through the app's own services."""

import asyncio
import sys

from app.db.database import get_db_context
from app.models.enum_model import HardwareModel
from app.schemas.device_schema import (
    DeviceIdentity,
    DeviceRegisterRequest,
    DeviceTelemetryIn,
)
from app.services.core.device_core_service import DeviceCoreService


async def main() -> None:
    async with get_db_context() as db:
        devices = DeviceCoreService(db)
        registration = await devices.register(
            DeviceRegisterRequest(
                mac_address="02:00:00:5c:4e:01",
                hardware_model=HardwareModel.D1001,
                firmware_version="2026.12.14+screens",
            )
        )
        identity = await devices.claim(registration.claim_code, "Office Desk")
        assert identity is not None
        # Before the first one's report: the list has the last heard from first, and the run follows it.
        if "second" in sys.argv[1:]:
            other = await devices.register(
                DeviceRegisterRequest(
                    mac_address="02:00:00:5c:4e:02",
                    hardware_model=HardwareModel.D1001,
                    firmware_version="2026.12.14+screens",
                )
            )
            assert await devices.claim(other.claim_code, "Kitchen") is not None
        await devices.telemetry(
            DeviceIdentity(id=identity.id, status=identity.status, pending=False),
            DeviceTelemetryIn(
                firmware_version="2026.12.14+screens",
                wifi_rssi=-61,
                battery_voltage=4.12,
                on_ac=True,
                is_charging=True,
                vsys_pg=False,
                free_heap_bytes=182_000,
                min_heap_bytes=141_000,
                uptime_seconds=93_784,
            ),
        )
    print(identity.id, registration.api_key, sep="\n")


if __name__ == "__main__":
    asyncio.run(main())
