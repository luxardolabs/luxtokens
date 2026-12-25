"""The JSON API's dependencies: the request's session, its services, the OTLP intake's checks
(its bearer token, and its body read within a size limit), and a desk display's key."""

import hmac
import ipaddress
import zlib
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, status
from limits import parse as parse_limit
from slowapi.util import get_remote_address
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.db.database import get_db, get_db_context
from app.models.enum_model import DeviceStatus
from app.schemas.device_schema import DeviceIdentity
from app.services.core.device_core_service import (
    DeviceCoreService,
    DeviceKeyError,
    is_well_formed_key,
)
from app.services.core.otlp_ingest_core_service import OtlpIngestCoreService

DbSession = Annotated[AsyncSession, Depends(get_db, scope="function")]

BEARER = "bearer "
GZIP_WBITS = 16 + zlib.MAX_WBITS


def _otlp_rate_limit() -> str:
    """OTLP__RATE_LIMIT, read on each call so a changed setting applies."""
    return settings.otlp.rate_limit


@limiter.limit(_otlp_rate_limit)
async def require_otlp_token(request: Request, response: Response) -> None:
    """Refuse (401) an export without `Authorization: Bearer <OTLP__TOKEN>`, compared in
    constant time; every call counts against OTLP__RATE_LIMIT for the client's address (429).
    The header is read here, inside the limit, so nothing about it is refused uncounted."""
    expected = settings.otlp.token.get_secret_value().encode()
    authorization = request.headers.get("Authorization")
    given = b""
    if authorization is not None and authorization[: len(BEARER)].lower() == BEARER:
        given = authorization[len(BEARER) :].strip().encode()
    if not hmac.compare_digest(given, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="a valid bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )


def otlp_encoding(request: Request) -> str:
    """The export's Content-Type (parameters ignored), or 415. It reads only that
    representation header and compares it with literals, so it refuses no credential guess
    and the token's rate limit still counts every one (FLEET-RATE-LIMIT-STANDARD §3). The
    handler turns it into an OtlpEncoding, after the token check."""
    media_type = (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    )
    if media_type not in ("application/x-protobuf", "application/json"):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Content-Type must be application/x-protobuf or application/json",
        )
    return media_type


async def read_otlp_body(request: Request) -> bytes:
    """The export's body, gunzipped when sent gzip, refused (413) past OTLP__MAX_BODY_BYTES
    before or after inflating, (400) when the gzip is not one whole member (part of it would be
    stored as if it were all), and (415) in any other content encoding. Called by the handler,
    after the token check and its rate limit, so a refusal here is never an uncounted guess."""
    limit = settings.otlp.max_body_bytes
    encoding = (request.headers.get("Content-Encoding") or "identity").strip().lower()
    if encoding not in ("identity", "gzip"):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Content-Encoding must be gzip or none",
        )
    received = bytearray()
    async for chunk in request.stream():
        received += chunk
        if len(received) > limit:
            raise _too_large(limit)
    if encoding == "identity":
        return bytes(received)
    inflater = zlib.decompressobj(GZIP_WBITS)
    try:
        body = inflater.decompress(bytes(received), limit + 1)
    except zlib.error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="the gzip body is corrupt"
        ) from None
    if len(body) > limit or inflater.unconsumed_tail:
        raise _too_large(limit)
    if not inflater.eof or inflater.unused_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="the gzip body is not one whole member",
        )
    return body


def _too_large(limit: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        detail=f"the export is larger than {limit} bytes",
    )


def get_otlp_ingest_service(db: DbSession) -> OtlpIngestCoreService:
    """The OTLP intake, in the request's transaction."""
    return OtlpIngestCoreService(db)


OtlpIngestServiceDep = Annotated[
    OtlpIngestCoreService, Depends(get_otlp_ingest_service)
]
OtlpToken = Annotated[None, Depends(require_otlp_token)]
OtlpEncodingDep = Annotated[str, Depends(otlp_encoding)]


# A device calls config every 300 s (every 10-15 s while it waits to be claimed). Its calls are
# counted per address AND key, so a client sending other keys from the same address (behind one
# NAT or VPN) cannot use up a display's allowance. Refused keys are counted per address on their
# own (REFUSED_KEY_LIMIT, then 429): a client guessing keys (2^256 of them) is held to that.
DEVICE_RATE_LIMIT = "120/minute"
REFUSED_KEY_LIMIT = parse_limit("60/minute")
RETRY_AFTER_S = "60"


# A device registers on first boot and after a 401; anything more is a loop or a flood.
REGISTER_RATE_LIMIT = "10/hour"
# The addresses one IPv6 network hands a single machine: it picks any of them at will.
IPV6_CLIENT_PREFIX = 64


def client_network(request: Request) -> str:
    """The client a registration is counted for: its IPv4 address (an IPv4-mapped IPv6 one
    unwrapped), or the /64 of its IPv6 address, whose 2^64 addresses are one machine's to use.
    An address that does not parse stays as it is."""
    given = get_remote_address(request)
    try:
        address = ipaddress.ip_address(given)
    except ValueError:
        return given
    if isinstance(address, ipaddress.IPv4Address):
        return str(address)
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(
        ipaddress.IPv6Network((address.packed, IPV6_CLIENT_PREFIX), strict=False)
    )


def get_device_service(db: DbSession) -> DeviceCoreService:
    """The device lifecycle, in the request's transaction."""
    return DeviceCoreService(db)


DeviceServiceDep = Annotated[DeviceCoreService, Depends(get_device_service)]


def _presented_key(request: Request) -> str:
    authorization = request.headers.get("Authorization")
    if authorization is not None and authorization[: len(BEARER)].lower() == BEARER:
        return authorization[len(BEARER) :].strip()
    return ""


def device_rate_key(request: Request) -> str:
    """The client's address and the key it presents (its first characters, never the secret
    part): one display's calls, apart from anything else its address sends."""
    return f"{get_remote_address(request)}|{_presented_key(request)[:12]}"


def _too_many(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=detail,
        headers={"Retry-After": RETRY_AFTER_S},
    )


@limiter.limit(DEVICE_RATE_LIMIT, key_func=device_rate_key)
async def require_device(
    request: Request, response: Response, devices: DeviceServiceDep
) -> DeviceIdentity:
    """The device whose `Authorization: Bearer <api_key>` this is, or 401 (its device forgets
    its id and key and registers again). Every call counts against DEVICE_RATE_LIMIT for its
    address and key. A refused key (malformed, or matching no device) also counts against
    REFUSED_KEY_LIMIT for its address, and past it is answered 429 instead of 401; a malformed
    one is refused before any lookup. A valid key is never counted there, so a working display
    is not refused for what another client at its address sends."""
    return await _identified(request, devices.authenticate)


async def _identified(
    request: Request, authenticate: Callable[[str], Awaitable[DeviceIdentity]]
) -> DeviceIdentity:
    """The device the request's key names, by `authenticate`; a refused key counts against
    REFUSED_KEY_LIMIT for its address (429 past it, 401 before)."""
    key = _presented_key(request)
    try:
        if not is_well_formed_key(key):
            raise DeviceKeyError
        return await authenticate(key)
    except DeviceKeyError:
        if not limiter.limiter.hit(
            REFUSED_KEY_LIMIT, "device-refused-key", get_remote_address(request)
        ):
            raise _too_many("too many refused device keys from this address") from None
        raise _unauthorized() from None


async def _authenticated_alone(key: str) -> DeviceIdentity:
    """The key's device and its settings' version, looked up in a session of its own, closed
    (and its row lock released, its seen time committed) before this returns."""
    async with get_db_context() as db:
        return await DeviceCoreService(db).authenticate_reader(key)


@limiter.limit(DEVICE_RATE_LIMIT, key_func=device_rate_key)
async def require_reading_device(
    request: Request, response: Response
) -> DeviceIdentity:
    """As require_device, for routes that only read the usage store: the key is checked in a
    session of its own, so the request holds no connection or device-row lock while the store's
    reads take theirs from the same pool."""
    return await _identified(request, _authenticated_alone)


async def require_claimed_device(
    device: Annotated[DeviceIdentity, Depends(require_reading_device)],
) -> DeviceIdentity:
    """A device an admin has claimed and not disabled, by its own key: the usage reads serve
    only those. A pending key (a re-registration no admin has claimed yet) or an unclaimed or
    disabled device is refused (403)."""
    if device.pending or device.status is not DeviceStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="this device is not claimed",
        )
    return device


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="a valid device key is required",
        headers={"WWW-Authenticate": "Bearer"},
    )


@limiter.limit(REGISTER_RATE_LIMIT, key_func=client_network)
async def limit_registration(request: Request, response: Response) -> None:
    """Counts a registration against REGISTER_RATE_LIMIT for the client (client_network; 429)."""


CurrentDevice = Annotated[DeviceIdentity, Depends(require_device)]
# The claimed display a usage read is for, with its settings' version.
ClaimedDevice = Annotated[DeviceIdentity, Depends(require_claimed_device)]
RegistrationLimit = Annotated[None, Depends(limit_registration)]
