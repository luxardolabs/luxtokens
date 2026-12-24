"""What each Claude model charges for cached and plain prompt tokens, and what caching saved at those
prices. A new model, or a change of price, is an entry here: a model not listed shows its saving as
unknown."""

from collections.abc import Mapping
from typing import NamedTuple

# A prompt of more tokens than this pays a model's second price, where it has two.
LONG_PROMPT = 100_000


class CachePrice(NamedTuple):
    """USD per million tokens: plain input, 5-minute cache write, 1-hour cache write, cache read."""

    input: float
    write_5m: float
    write_1h: float
    read: float


# platform.claude.com pricing, fetched 2026-12-23. Per model: the price for a
# prompt of at most LONG_PROMPT tokens, then above it (the same twice where there is one price).
_FABLE_5_2 = CachePrice(8.00, 10.00, 16.00, 0.20)
_FABLE_5_1 = CachePrice(10.00, 12.50, 20.00, 0.25)
_FABLE_5 = CachePrice(10.00, 12.50, 20.00, 1.00)
_OPUS = CachePrice(4.00, 5.00, 8.00, 0.20)
_OPUS_5 = CachePrice(5.00, 6.25, 10.00, 0.50)
_SONNET = CachePrice(2.00, 2.50, 4.00, 0.10)
_SONNET_5 = CachePrice(2.00, 2.50, 4.00, 0.20)
_SONNET_4_6 = CachePrice(3.00, 3.75, 6.00, 0.30)
CACHE_PRICES: Mapping[str, tuple[CachePrice, CachePrice]] = {
    "claude-fable-5-2": (_FABLE_5_2, _FABLE_5_2),
    "claude-fable-5-1": (_FABLE_5_1, _FABLE_5_1),
    "claude-fable-5": (_FABLE_5, _FABLE_5),
    "claude-opus-5-6": (_OPUS, _OPUS),
    "claude-opus-5-5": (_OPUS, _OPUS),
    "claude-opus-5": (_OPUS_5, _OPUS_5),
    "claude-opus-4-8": (_OPUS_5, _OPUS_5),
    "claude-opus-4-7": (_OPUS_5, _OPUS_5),
    "claude-opus-4-6": (_OPUS_5, _OPUS_5),
    "claude-sonnet-5-6": (_SONNET, _SONNET),
    "claude-sonnet-5-5": (_SONNET, _SONNET),
    "claude-sonnet-5": (_SONNET_5, _SONNET_5),
    "claude-sonnet-4-6": (_SONNET_4_6, _SONNET_4_6),
    "claude-haiku-5-5": (
        CachePrice(0.10, 0.125, 0.20, 0.01),
        CachePrice(0.50, 0.625, 1.00, 0.05),
    ),
}


def cache_saved_usd(
    price: CachePrice, read: int, write_5m: int, write_1h: int
) -> float:
    """What caching saved against sending the same tokens as plain input: each read costs less
    than input, each write costs more."""
    return (
        read * (price.input - price.read)
        - write_5m * (price.write_5m - price.input)
        - write_1h * (price.write_1h - price.input)
    ) / 1_000_000
