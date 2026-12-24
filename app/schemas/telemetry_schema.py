"""Claude Code's telemetry as the intake decodes it: rows for the store, and an export's outcome."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.core.otlp_types import AttributeValue
from app.models.enum_model import OtlpEncoding


class MetricPointRecord(BaseModel):
    """One delta data point, ready to store (a `claude_metric` row)."""

    model_config = ConfigDict(frozen=True)

    time: datetime
    start_time: datetime | None
    name: str
    unit: str | None
    value: float
    session_id: str | None
    host_name: str | None
    repository: str | None
    model: str | None
    type: str | None
    attributes: dict[str, AttributeValue]
    series_key: str


class EventRecord(BaseModel):
    """One event (an OTLP log record), ready to store (a `claude_event` row)."""

    model_config = ConfigDict(frozen=True)

    time: datetime
    name: str
    session_id: str | None
    host_name: str | None
    repository: str | None
    model: str | None
    body: str | None
    attributes: dict[str, AttributeValue]
    series_key: str


class DecodedExport[RecordT: BaseModel](BaseModel):
    """What one export request decoded to: the records to store, and how many points or records
    it carried that cannot be stored, with why."""

    records: list[RecordT]
    rejected: int = 0
    reason: str = ""


class OtlpReply(BaseModel):
    """The answer to an export: the encoded ExportServiceResponse and its encoding."""

    model_config = ConfigDict(frozen=True)

    content: bytes
    encoding: OtlpEncoding
