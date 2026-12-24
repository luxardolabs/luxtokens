"""The device API a desk display runs against (docs/API.md, "Device API").

A device registers without a key, then sends `Authorization: Bearer <api_key>` on every call; a
key that names another device than the path's `{device_id}` is refused (403).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import Response
from slowapi.util import get_remote_address

from app.api.deps import CurrentDevice, DeviceServiceDep, RegistrationLimit
from app.schemas.device_schema import (
    ClaimCode,
    DeviceConfig,
    DeviceIdentity,
    DeviceRegisterRequest,
    DeviceRegistration,
    DeviceTelemetryIn,
    DeviceText,
    PanelSettings,
    TelemetryAck,
)
from app.schemas.envelope_schema import DataResponse
from app.services.core.device_core_service import DeviceStateError

router = APIRouter(prefix="/devices")


def _own(device: DeviceIdentity, device_id: uuid.UUID) -> DeviceIdentity:
    if device.id != device_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="this key belongs to another device",
        )
    return device


@router.post(
    "/register",
    name="api.devices.register",
    status_code=status.HTTP_201_CREATED,
    response_model=DataResponse[DeviceRegistration],
)
async def register(
    request: Request,
    _limit: RegistrationLimit,
    body: DeviceRegisterRequest,
    devices: DeviceServiceDep,
) -> DataResponse[DeviceRegistration]:
    """Register a device (or re-register it): its id, its key (shown once) and a claim code.
    Like every answer outside /static, it carries `Cache-Control: no-store`."""
    return DataResponse(data=await devices.register(body, get_remote_address(request)))


@router.get(
    "/{device_id}/config",
    name="api.devices.config",
    response_model=DataResponse[DeviceConfig],
)
async def config(
    request: Request,
    device_id: uuid.UUID,
    device: CurrentDevice,
    devices: DeviceServiceDep,
    firmware_version: Annotated[DeviceText | None, Query(max_length=50)] = None,
) -> DataResponse[DeviceConfig]:
    """What the device shows, how often it reads, and the firmware it should run. An update's
    link is on the address the device called: the app answers only ALLOWED_HOSTS, and takes
    the scheme from the edge proxy's forwarded header alone."""
    origin = str(request.base_url).rstrip("/")
    return DataResponse(
        data=await devices.config(_own(device, device_id), firmware_version, origin)
    )


@router.patch(
    "/{device_id}/settings",
    name="api.devices.settings",
    response_model=DataResponse[DeviceConfig],
)
async def save_settings(
    request: Request,
    device_id: uuid.UUID,
    body: PanelSettings,
    device: CurrentDevice,
    devices: DeviceServiceDep,
) -> DataResponse[DeviceConfig]:
    """Save what the display's gear panel changed (its brightness, its theme) and answer the
    config it now reads, as GET /config would. 409 unless the display is claimed and on; 422
    for a theme pack the stylesheet does not have, or a body that sets nothing else."""
    origin = str(request.base_url).rstrip("/")
    try:
        saved = await devices.save_panel(_own(device, device_id), body, origin)
    except DeviceStateError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="only a claimed display that is turned on saves its settings",
        ) from None
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)
        ) from None
    return DataResponse(data=saved)


@router.get(
    "/{device_id}/firmware/{version}",
    name="api.devices.firmware",
    response_class=Response,
)
async def firmware(
    device_id: uuid.UUID,
    version: str,
    device: CurrentDevice,
    devices: DeviceServiceDep,
) -> Response:
    """The OTA image `/config` offered this device (its MD5 in `X-MD5`), whole, as luxwx's
    download sends it; 404 for any other version, or a device that is not claimed and
    active."""
    found = await devices.firmware_image(_own(device, device_id), version)
    if found is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="no such firmware"
        )
    image, md5 = found
    return Response(
        content=image,
        media_type="application/octet-stream",
        headers={
            "Content-Length": str(len(image)),
            "Content-Disposition": f'attachment; filename="luxtokens-{version}.ota.bin"',
            "X-MD5": md5,
        },
    )


@router.post(
    "/{device_id}/telemetry",
    name="api.devices.telemetry",
    response_model=DataResponse[TelemetryAck],
)
async def telemetry(
    device_id: uuid.UUID,
    body: DeviceTelemetryIn,
    device: CurrentDevice,
    devices: DeviceServiceDep,
) -> DataResponse[TelemetryAck]:
    """Store the device's report; `crash_stored` says whether the crash it carried is stored."""
    stored = await devices.telemetry(_own(device, device_id), body)
    return DataResponse(data=TelemetryAck(crash_stored=stored))


@router.post(
    "/{device_id}/refresh-claim-code",
    name="api.devices.refresh_claim_code",
    response_model=DataResponse[ClaimCode],
)
async def refresh_claim_code(
    device_id: uuid.UUID,
    device: CurrentDevice,
    devices: DeviceServiceDep,
) -> DataResponse[ClaimCode]:
    """A fresh claim code; 409 when the device is already claimed or turned off."""
    code = await devices.refresh_claim_code(_own(device, device_id))
    if code is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="the device is not waiting to be claimed",
        )
    return DataResponse(data=code)
