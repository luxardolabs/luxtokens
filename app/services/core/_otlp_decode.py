"""OTLP export requests (protobuf or JSON) to the rows the store keeps.

Pure functions, no I/O: each request decodes to the records it carries plus a count of the points
or records that cannot be stored and why, which the answer reports as a partial success.

Metrics are stored as deltas, so a sum point is kept only with delta temporality (Claude Code's
default): a cumulative point summed over a window would count every earlier value again. A
histogram, exponential histogram or summary carries no single value to keep.

One export is bounded in what it becomes, not only in the bytes it is sent as: how many entries
and records it carries and how much attribute text its rows would hold (an attribute of the
resource is copied to each of them) are limited, and past either the export is refused whole. A
point past VALUE_MAX, or a time outside the store's span, is counted as rejected.
"""

import hashlib
import json
import math
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from google.protobuf import json_format
from google.protobuf.descriptor import Descriptor, FieldDescriptor
from google.protobuf.message import DecodeError, Message
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.metrics.v1.metrics_pb2 import (
    AggregationTemporality,
    Metric,
    NumberDataPoint,
)

from app.core.otlp_types import AttributeValue, OtlpDecodeError
from app.crud.usage_crud import spelled_number
from app.models.enum_model import OtlpEncoding
from app.schemas.telemetry_schema import DecodedExport, EventRecord, MetricPointRecord

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# The attributes the store also keeps as columns.
SESSION_ID = "session.id"
HOST_NAME = "host.name"
REPOSITORY = "vcs.repository.name"
MODEL = "model"
TYPE = "type"
EVENT_NAME = "event.name"

CUMULATIVE_REJECTED = (
    "cumulative sum points are not stored: export with delta temporality"
)
SHAPE_REJECTED = "histogram, exponential histogram and summary points are not stored"
UNTIMED_REJECTED = (
    "points with no time or no finite value, and records with no time, are not stored"
)
VALUE_REJECTED = "points with a value past 1e15 are not stored"
TIME_REJECTED = "points and records dated outside the store's span are not stored"

# No delta of cost, tokens or lines comes near this; sums of values within it cannot overflow.
VALUE_MAX = 1e15
# What one export may carry: its resources, scopes, metrics and records together, and, for an
# OTLP/JSON body, its JSON objects. A body of the intake's 4 MiB holding real points is far below.
MAX_ENTRIES = 50_000
MAX_JSON_OBJECTS = 200_000
# The attribute text of all its rows together.
MAX_ROW_TEXT = 32 * 1024 * 1024
# A tag (what the pages group and filter by) and an indexed column are kept to this many UTF-8
# bytes: an index row holds about 2,700, and every page and display lists tags whole.
TAG_MAX_BYTES = 512
TAGS = frozenset(
    {
        "session.id",
        "host.name",
        "vcs.repository.name",
        "model",
        "type",
        "event.name",
        "user.email",
        "user.id",
        "effort",
        "skill.name",
        "mcp_server.name",
        "tool_name",
        "hook_name",
        "agent_type",
        "agent.name",
        "agent_id",
        "command_name",
        "trigger",
        "transport_type",
        "query_source",
        "decision",
        "source",
    }
)


# An event's times, in ms, and the longest that is one (11.6 days): past it a time is a sender's
# mistake, and no figure counts it.
TIMES = frozenset({"duration_ms", "total_duration_ms", "ttft_ms"})
MAX_MS = 10**9
# A time spelled as every read takes it.
_PLAIN_MS = re.compile(r"[0-9]{1,10}(\.[0-9]{1,6})?", re.ASCII)


class Span(NamedTuple):
    """The times the store takes: `first <= time <= last`."""

    first: datetime
    last: datetime


# What PostgreSQL cannot store in text or JSONB: NUL, and a UTF-16 surrogate standing alone (an
# OTLP/JSON exporter in JavaScript writes a string cut mid-emoji as a lone `\ud83d` escape).
_UNSTORABLE = str.maketrans({0: "\ufffd", **dict.fromkeys(range(55296, 57344), "�")})


def clean(text: str) -> str:
    """Text PostgreSQL can store: NUL and lone surrogates become U+FFFD, the rest is kept."""
    return text.translate(_UNSTORABLE)


def clean_json(value: object) -> object:
    """A parsed OTLP/JSON document with every string (keys too) made storable."""
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, list):
        return [clean_json(v) for v in value]
    if isinstance(value, dict):
        return {clean(str(k)): clean_json(v) for k, v in value.items()}
    return value


def _refuse_many_objects(document: dict[str, object]) -> None:
    """Refuse a JSON body of more than MAX_JSON_OBJECTS objects, before each is walked again."""
    seen = 0
    waiting: list[object] = [document]
    while waiting:
        value = waiting.pop()
        if isinstance(value, dict):
            seen += 1
            waiting.extend(value.values())
        elif isinstance(value, list):
            seen += sum(1 for v in value if v == {})
            waiting.extend(v for v in value if v != {})
        if seen > MAX_JSON_OBJECTS:
            raise OtlpDecodeError(
                f"the export holds more than {MAX_JSON_OBJECTS} objects"
            )


def _parse[MessageT: Message](
    message: MessageT, body: bytes, encoding: OtlpEncoding
) -> MessageT:
    """Fill `message` from the body in its encoding, or raise OtlpDecodeError. An OTLP/JSON body
    is cleaned before protobuf reads it, and a protobuf body whose strings carry lone surrogates
    is read again with them replaced, so one unstorable string does not refuse the export."""
    try:
        if encoding is OtlpEncoding.PROTOBUF:
            _parse_protobuf(message, body)
        else:
            document = json.loads(body.decode("utf-8"))
            if not isinstance(document, dict):
                raise OtlpDecodeError(
                    "not an OTLP application/json body: not an object"
                )
            _refuse_many_objects(document)
            json_format.ParseDict(
                clean_json(document), message, ignore_unknown_fields=True
            )
    except (
        DecodeError,
        json_format.ParseError,
        ValueError,
        TypeError,
        RecursionError,
    ) as e:
        if isinstance(e, OtlpDecodeError):
            raise
        raise OtlpDecodeError(f"not an OTLP {encoding.value} body: {e}") from e
    return message


# A lone UTF-16 surrogate as some protobuf writers encode it (WTF-8: ED A0..BF xx), and its
# same-length replacement, U+FFFD (EF BF BD): the message's framing is unchanged.
_LONE_SURROGATE = re.compile(rb"\xed[\xa0-\xbf][\x80-\xbf]")
_REPLACEMENT = "�".encode()
# Protobuf wire types (groups, 3 and 4, are not used by OTLP).
_VARINT, _FIXED64, _LENGTH_DELIMITED, _FIXED32 = 0, 1, 2, 5


def _parse_protobuf(message: Message, body: bytes) -> None:
    """Parse protobuf wire bytes; when they do not decode, read them once more with every lone
    surrogate replaced inside the fields the schema declares `string`, and nowhere else."""
    try:
        message.ParseFromString(body)
    except DecodeError:
        repaired = bytearray(body)
        if not _repair_strings(repaired, 0, len(repaired), message.DESCRIPTOR):
            raise
        message.Clear()
        message.ParseFromString(bytes(repaired))


def _varint(buf: bytearray, pos: int, end: int) -> tuple[int, int]:
    """The varint at `pos` and the position after it; DecodeError past `end` or 10 bytes."""
    value = shift = 0
    while pos < end and shift < 70:
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
    raise DecodeError("truncated varint")


def _repair_strings(
    buf: bytearray, start: int, end: int, descriptor: Descriptor
) -> bool:
    """Replace, in place, every lone surrogate inside a `string` field of the message encoded in
    buf[start:end] (and of the messages nested in it); every other byte is left as it is. Each
    replacement is as long as what it replaces, so no length or tag moves. True when any changed."""
    changed = False
    pos = start
    while pos < end:
        key, pos = _varint(buf, pos, end)
        number, wire_type = key >> 3, key & 7
        if wire_type == _VARINT:
            _, pos = _varint(buf, pos, end)
        elif wire_type == _FIXED64:
            pos += 8
        elif wire_type == _FIXED32:
            pos += 4
        elif wire_type == _LENGTH_DELIMITED:
            length, pos = _varint(buf, pos, end)
            stop = pos + length
            if stop > end:
                raise DecodeError("truncated length-delimited field")
            field = descriptor.fields_by_number.get(number)
            if field is not None and field.type == FieldDescriptor.TYPE_STRING:
                payload = bytes(buf[pos:stop])
                repaired = _LONE_SURROGATE.sub(_REPLACEMENT, payload)
                if repaired != payload:
                    buf[pos:stop] = repaired
                    changed = True
            elif field is not None and field.type == FieldDescriptor.TYPE_MESSAGE:
                changed |= _repair_strings(buf, pos, stop, field.message_type)
            pos = stop
        else:
            raise DecodeError(f"unsupported wire type {wire_type}")
    if pos != end:
        raise DecodeError("field runs past its message")
    return changed


def _value(value: AnyValue) -> AttributeValue | None:
    """An AnyValue as JSON, or None for an empty one."""
    match value.WhichOneof("value"):
        case "string_value":
            return clean(value.string_value)
        case "bool_value":
            return value.bool_value
        case "int_value":
            return value.int_value
        case "double_value":
            # JSONB has no NaN or Infinity: a non-finite number is kept as its name.
            number = value.double_value
            return number if math.isfinite(number) else str(number)
        case "bytes_value":
            return value.bytes_value.hex()
        case "array_value":
            return [v for v in map(_value, value.array_value.values) if v is not None]
        case "kvlist_value":
            return attributes(value.kvlist_value.values)
        case _:
            return None


def attributes(pairs: Iterable[KeyValue]) -> dict[str, AttributeValue]:
    """Key-value pairs as a dict; an empty value is left out, and a later key wins."""
    out: dict[str, AttributeValue] = {}
    for pair in pairs:
        value = _value(pair.value)
        if value is not None:
            out[clean(pair.key)] = value
    return out


def _text(attrs: dict[str, AttributeValue], key: str) -> str | None:
    """A column's value: the attribute as text (cut as a tag is) when it is a non-empty scalar,
    else None."""
    text = _sent(attrs, key)
    return None if text is None else cut(text)


def _sent(attrs: dict[str, AttributeValue], key: str) -> str | None:
    """The attribute as text, whole, when it is a non-empty scalar; else None."""
    value = attrs.get(key)
    if value is None or isinstance(value, (list, dict)):
        return None
    text = str(value).lower() if isinstance(value, bool) else str(value)
    return text or None


def _instant(nanos: int) -> datetime | None:
    """Nanoseconds since the epoch as a UTC instant (to the microsecond); None for 0 (unset)."""
    return _EPOCH + timedelta(microseconds=nanos // 1000) if nanos > 0 else None


def cut(text: str, limit: int = TAG_MAX_BYTES) -> str:
    """`text` kept to `limit` bytes of UTF-8, at a character's edge."""
    if len(text) * 4 <= limit:
        return text
    return text.encode()[:limit].decode(errors="ignore")


def metric_name(name: str) -> str:
    """A metric's name as its rows hold it: within TAG_MAX_BYTES as sent, a longer one cut, with
    the md5 of the whole after it, so two long names that start alike stay two."""
    name = clean(name)
    if cut(name) == name:
        return name
    digest = hashlib.md5(name.encode(), usedforsecurity=False).hexdigest()
    return f"{cut(name, TAG_MAX_BYTES - len(digest) - 1)}~{digest}"


def cut_tags(attrs: dict[str, AttributeValue]) -> dict[str, AttributeValue]:
    """The attributes as stored: each tag kept to TAG_MAX_BYTES (an array or key-value list as
    its JSON text, the label the reads show), the rest whole."""
    return {k: _cut_tag(v) if k in TAGS else v for k, v in attrs.items()}


def _cut_tag(value: AttributeValue) -> AttributeValue:
    if isinstance(value, (list, dict)):
        return cut(json.dumps(value, ensure_ascii=False))
    return cut(value) if isinstance(value, str) else value


def bound_times(attrs: dict[str, AttributeValue]) -> dict[str, AttributeValue]:
    """An event's attributes as stored: each of TIMES to a millionth of a ms and in [0, MAX_MS],
    one outside it left out, so a read of the event and the daily rollup, which takes a plain
    decimal of six places at most, count the same time. One that is no number is kept as sent:
    no read takes it."""
    out = dict(attrs)
    for key in TIMES & attrs.keys():
        value = attrs[key]
        ms = spelled_number(value) if isinstance(value, str) else value
        if isinstance(ms, bool) or not isinstance(ms, int | float):
            continue
        if not 0 <= ms <= MAX_MS:
            del out[key]
        elif not (isinstance(value, str) and _PLAIN_MS.fullmatch(value)):
            out[key] = round(ms, 6)
    return out


def _text_size(attrs: dict[str, AttributeValue]) -> int:
    return len(json.dumps(attrs, default=str))


class _Budget:
    """What one export has spent of MAX_ENTRIES and MAX_ROW_TEXT; past either it is refused."""

    def __init__(self) -> None:
        self.entries = 0
        self.text = 0

    def enter(self, entries: Sequence[object]) -> None:
        self.entries += len(entries)
        if self.entries > MAX_ENTRIES:
            raise OtlpDecodeError(f"the export carries more than {MAX_ENTRIES} entries")

    def row(self, shared_size: int, own: dict[str, AttributeValue]) -> None:
        """One more row: what it shares with its neighbours (each row holds a copy) and its own
        attributes."""
        self.text += shared_size + _text_size(own)
        if self.text > MAX_ROW_TEXT:
            raise OtlpDecodeError(
                f"the export's rows would hold more than {MAX_ROW_TEXT} bytes of attributes"
            )


def _in_span(time: datetime, span: Span | None) -> bool:
    return span is None or span.first <= time <= span.last


def series_key(*parts: object) -> str:
    """md5 of the parts' canonical JSON: the same series always gets the same key."""
    canonical = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.md5(canonical.encode(), usedforsecurity=False).hexdigest()


def _point_value(point: NumberDataPoint) -> float | None:
    match point.WhichOneof("value"):
        case "as_double":
            # A NaN or infinite delta would turn every sum over its window into NaN.
            return point.as_double if math.isfinite(point.as_double) else None
        case "as_int":
            return float(point.as_int)
        case _:
            return None


def decode_metrics(
    body: bytes, encoding: OtlpEncoding, span: Span | None = None
) -> DecodedExport[MetricPointRecord]:
    """An ExportMetricsServiceRequest to one record per storable data point (dated in `span`,
    when given)."""
    budget = _Budget()
    request = _parse(ExportMetricsServiceRequest(), body, encoding)
    records: list[MetricPointRecord] = []
    rejected = 0
    reasons: list[str] = []
    budget.enter(request.resource_metrics)
    for resource_metrics in request.resource_metrics:
        resource = attributes(resource_metrics.resource.attributes)
        resource_size = _text_size(resource)
        budget.enter(resource_metrics.scope_metrics)
        for scope_metrics in resource_metrics.scope_metrics:
            budget.enter(scope_metrics.metrics)
            for metric in scope_metrics.metrics:
                kind = metric.WhichOneof("data")
                if kind == "sum":
                    points = metric.sum.data_points
                    if (
                        metric.sum.aggregation_temporality
                        != AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA
                    ):
                        rejected += len(points)
                        reasons.append(CUMULATIVE_REJECTED)
                        continue
                elif kind == "gauge":
                    points = metric.gauge.data_points
                else:
                    rejected += _shape_count(metric)
                    reasons.append(SHAPE_REJECTED)
                    continue
                budget.enter(points)
                # Every point's row holds a copy of both: bounded once, counted per row.
                name, unit = metric_name(metric.name), cut(clean(metric.unit))
                shared_size = resource_size + len(name) + len(unit)
                for point in points:
                    refused = _point_refused(point, span)
                    if refused is not None:
                        rejected += 1
                        reasons.append(refused)
                        continue
                    own = attributes(point.attributes)
                    budget.row(shared_size, own)
                    record = _metric_record(name, unit, {**resource, **own}, point)
                    if record is not None:
                        records.append(record)
    return DecodedExport(records=records, rejected=rejected, reason=_reason(reasons))


def _shape_count(metric: Metric) -> int:
    """How many data points a histogram, exponential histogram or summary metric carries."""
    match metric.WhichOneof("data"):
        case "histogram":
            return len(metric.histogram.data_points)
        case "exponential_histogram":
            return len(metric.exponential_histogram.data_points)
        case "summary":
            return len(metric.summary.data_points)
        case _:
            return 0


def _point_refused(point: NumberDataPoint, span: Span | None) -> str | None:
    """Why the point is not stored, or None when it is."""
    time = _instant(point.time_unix_nano)
    value = _point_value(point)
    if time is None or value is None:
        return UNTIMED_REJECTED
    if abs(value) > VALUE_MAX:
        return VALUE_REJECTED
    return None if _in_span(time, span) else TIME_REJECTED


def _metric_record(
    name: str,
    unit: str,
    attrs: dict[str, AttributeValue],
    point: NumberDataPoint,
) -> MetricPointRecord | None:
    time = _instant(point.time_unix_nano)
    value = _point_value(point)
    if time is None or value is None:
        return None
    return metric_point(
        time=time,
        start_time=_instant(point.start_time_unix_nano),
        name=name,
        unit=unit,
        value=value,
        attrs=attrs,
    )


def metric_point(
    *,
    time: datetime,
    start_time: datetime | None,
    name: str,
    unit: str,
    value: float,
    attrs: dict[str, AttributeValue],
) -> MetricPointRecord:
    """One data point's row: its name (as metric_name gives it) and unit, its columns read from
    its attributes, its series key from its name and every attribute as sent, so two long values
    that are cut alike stay two series."""
    return MetricPointRecord(
        time=time,
        start_time=start_time,
        name=name,
        unit=unit or None,
        value=value,
        session_id=_text(attrs, SESSION_ID),
        host_name=_text(attrs, HOST_NAME),
        repository=_text(attrs, REPOSITORY),
        model=_text(attrs, MODEL),
        type=_text(attrs, TYPE),
        attributes=cut_tags(attrs),
        series_key=series_key(name, attrs),
    )


def decode_logs(
    body: bytes, encoding: OtlpEncoding, span: Span | None = None
) -> DecodedExport[EventRecord]:
    """An ExportLogsServiceRequest to one record per log record that has a time (in `span`, when
    given)."""
    budget = _Budget()
    request = _parse(ExportLogsServiceRequest(), body, encoding)
    records: list[EventRecord] = []
    rejected = 0
    reasons: list[str] = []
    budget.enter(request.resource_logs)
    for resource_logs in request.resource_logs:
        resource = attributes(resource_logs.resource.attributes)
        resource_size = _text_size(resource)
        budget.enter(resource_logs.scope_logs)
        for scope_logs in resource_logs.scope_logs:
            budget.enter(scope_logs.log_records)
            for log in scope_logs.log_records:
                time = _instant(log.time_unix_nano) or _instant(
                    log.observed_time_unix_nano
                )
                if time is None or not _in_span(time, span):
                    rejected += 1
                    reasons.append(UNTIMED_REJECTED if time is None else TIME_REJECTED)
                    continue
                own = attributes(log.attributes)
                budget.row(resource_size, own)
                records.append(
                    event(
                        time=time,
                        attrs={**resource, **own},
                        body=_body_text(_value(log.body)),
                    )
                )
    return DecodedExport(records=records, rejected=rejected, reason=_reason(reasons))


def event(
    *, time: datetime, attrs: dict[str, AttributeValue], body: str | None
) -> EventRecord:
    """One event's row: named by its `event.name` attribute (its body when it has none), its
    series key from its name, body and every attribute as sent (see metric_point)."""
    name = _sent(attrs, EVENT_NAME) or body or "(none)"
    return EventRecord(
        time=time,
        name=cut(name),
        session_id=_text(attrs, SESSION_ID),
        host_name=_text(attrs, HOST_NAME),
        repository=_text(attrs, REPOSITORY),
        model=_text(attrs, MODEL),
        body=body,
        attributes=bound_times(cut_tags(attrs)),
        series_key=series_key(name, body, attrs),
    )


def _body_text(value: AttributeValue | None) -> str | None:
    """A log record's body as text: a scalar as itself, an array or key-value list as JSON."""
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True)
    return str(value)


def _reason(reasons: list[str]) -> str:
    """The distinct reasons, in the order first met."""
    return "; ".join(dict.fromkeys(reasons))


def metrics_answer(rejected: int, reason: str, encoding: OtlpEncoding) -> bytes:
    """An ExportMetricsServiceResponse: empty for a full success, else the partial success."""
    response = ExportMetricsServiceResponse()
    if rejected:
        response.partial_success.rejected_data_points = rejected
        response.partial_success.error_message = reason
    return _encode(response, encoding)


def logs_answer(rejected: int, reason: str, encoding: OtlpEncoding) -> bytes:
    """An ExportLogsServiceResponse: empty for a full success, else the partial success."""
    response = ExportLogsServiceResponse()
    if rejected:
        response.partial_success.rejected_log_records = rejected
        response.partial_success.error_message = reason
    return _encode(response, encoding)


def _encode(message: Message, encoding: OtlpEncoding) -> bytes:
    """The response in the request's encoding: protobuf's wire bytes, or OTLP/JSON."""
    if encoding is OtlpEncoding.PROTOBUF:
        wire: bytes = message.SerializeToString()
        return wire
    text: str = json_format.MessageToJson(message, indent=None)
    return text.encode()
