"""The OTLP/HTTP intake Claude Code exports to.

Each machine sets OTEL_EXPORTER_OTLP_ENDPOINT to `<luxtokens>/api/v1/otlp` (the exporter appends
`/v1/metrics` and `/v1/logs`), OTEL_EXPORTER_OTLP_PROTOCOL to `http/protobuf` or `http/json`, and
OTEL_EXPORTER_OTLP_HEADERS to `Authorization=Bearer <OTLP__TOKEN>`. Each answer is the OTLP
ExportServiceResponse in the request's encoding, as the OTLP/HTTP specification sets.
"""

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.api.deps import (
    OtlpEncodingDep,
    OtlpIngestServiceDep,
    OtlpToken,
    read_otlp_body,
)
from app.core.otlp_types import OtlpDecodeError
from app.models.enum_model import OtlpEncoding

# The token check is each route's first dependency, so its rate limit counts every refusal.
router = APIRouter(prefix="/otlp/v1")


@router.post("/metrics", name="api.otlp.metrics", response_class=Response)
async def export_metrics(
    _token: OtlpToken,
    request: Request,
    encoding: OtlpEncodingDep,
    ingest: OtlpIngestServiceDep,
) -> Response:
    body = await read_otlp_body(request)
    try:
        reply = await ingest.export_metrics(body, OtlpEncoding(encoding))
    except OtlpDecodeError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)
        ) from e
    return Response(content=reply.content, media_type=reply.encoding.value)


@router.post("/logs", name="api.otlp.logs", response_class=Response)
async def export_logs(
    _token: OtlpToken,
    request: Request,
    encoding: OtlpEncodingDep,
    ingest: OtlpIngestServiceDep,
) -> Response:
    body = await read_otlp_body(request)
    try:
        reply = await ingest.export_logs(body, OtlpEncoding(encoding))
    except OtlpDecodeError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)
        ) from e
    return Response(content=reply.content, media_type=reply.encoding.value)
