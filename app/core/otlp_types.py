"""The OTLP intake's shared types: the JSON shape an attribute value takes, and the error an
export body that does not decode raises."""

# An OTLP AnyValue as JSON: a scalar, an array of values, or a key-value list (bytes as hex text).
type AttributeValue = (
    str | int | float | bool | list[AttributeValue] | dict[str, AttributeValue]
)


class OtlpDecodeError(ValueError):
    """The request body is not the OTLP message its Content-Type says it is."""
