"""The OTLP intake: decode an export, store what it carries, answer as OTLP/HTTP specifies.

An export whose body is not the message its encoding says raises OtlpDecodeError (the router's
400: the exporter does not retry it). A point or record that cannot be stored is counted in the
answer's partial success, with the reason, and the rest are stored: no value, a value or a time out
of bounds, a shape the store does not keep.

An export is decoded in a worker thread, two at a time: the app answers everything else meanwhile.
"""

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import telemetry_crud
from app.models.enum_model import OtlpEncoding
from app.schemas.telemetry_schema import OtlpReply
from app.services.core import _otlp_decode as decode
from app.services.core.usage_core_service import DATA_FLOOR

logger = logging.getLogger(__name__)

_DECODERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="otlp-decode")
# How far ahead of this server's clock a machine's own may be. Each week of times is a chunk of
# the store, kept for good, so times are taken from the first day of data to here and no others.
CLOCK_AHEAD = timedelta(days=1)


def _span() -> decode.Span:
    return decode.Span(first=DATA_FLOOR, last=datetime.now(UTC) + CLOCK_AHEAD)


class OtlpIngestCoreService:
    """Stores Claude Code's metrics and events, in the request's transaction."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def export_metrics(self, body: bytes, encoding: OtlpEncoding) -> OtlpReply:
        """Store an ExportMetricsServiceRequest's data points."""
        decoded = await asyncio.get_running_loop().run_in_executor(
            _DECODERS, decode.decode_metrics, body, encoding, _span()
        )
        stored = await telemetry_crud.insert_metric_points(self.db, decoded.records)
        logger.info(
            "otlp metrics stored",
            extra={
                "points": len(decoded.records),
                "stored": stored,
                "rejected": decoded.rejected,
            },
        )
        return OtlpReply(
            content=decode.metrics_answer(decoded.rejected, decoded.reason, encoding),
            encoding=encoding,
        )

    async def export_logs(self, body: bytes, encoding: OtlpEncoding) -> OtlpReply:
        """Store an ExportLogsServiceRequest's records as events."""
        decoded = await asyncio.get_running_loop().run_in_executor(
            _DECODERS, decode.decode_logs, body, encoding, _span()
        )
        stored = await telemetry_crud.insert_events(self.db, decoded.records)
        logger.info(
            "otlp events stored",
            extra={
                "records": len(decoded.records),
                "stored": stored,
                "rejected": decoded.rejected,
            },
        )
        return OtlpReply(
            content=decode.logs_answer(decoded.rejected, decoded.reason, encoding),
            encoding=encoding,
        )
