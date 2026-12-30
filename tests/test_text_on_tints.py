"""Words on a tint: every badge, note box and release badge is read at AA contrast (4.5:1) in every
theme pack, on the page, on a card and on a striped or hovered row; the panel's "live" keeps its
colour while its dot breathes.
"""

import re
from pathlib import Path

import pytest

from tests.test_theme_packs import APP_CSS, PACKS

ROOT = Path(__file__).resolve().parent.parent
BADGES = (ROOT / "app/templates/web/macros/badges.html").read_text()
CONFIG = (ROOT / "tailwind.config.js").read_text()
AA = 4.5

Rgb = tuple[float, float, float]

# How far each step of a scale leans to the text (positive) or the background (tailwind.config.js).
_STEP = re.compile(
    r"^\s+(\d+): (?:shade\(v|accent\(|ink\()?,? ?(-?\d+)\)", re.MULTILINE
)
SCALE = dict(_STEP.findall(CONFIG.split("const scale = (v) => ({")[1].split("});")[0]))
BRAND = dict(_STEP.findall(CONFIG.split("brand: {")[1].split("}")[0]))
INK = dict(_STEP.findall(CONFIG.split("neutral: {")[1].split("}")[0]))
VARIABLE = dict(re.findall(r"(\w+): scale\('--([a-z0-9-]+)'\)", CONFIG))


def _rgb(hex_color: str) -> Rgb:
    r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return r, g, b


def _mix(a: Rgb, b: Rgb, share: float) -> Rgb:
    r, g, b_ = (x * share + y * (1 - share) for x, y in zip(a, b, strict=True))
    return r, g, b_


def _luminance(color: Rgb) -> float:
    r, g, b = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in color
    )
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: Rgb, b: Rgb) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _color(name: str, pack: dict[str, str]) -> Rgb:
    """What Tailwind draws `red-200`, `brand-300`, `neutral-300`, `fg` or `fg-subtle` with."""
    text, page = _rgb(pack["text"]), _rgb(pack["bg"])
    if name == "fg":
        return text
    if name in ("fg-subtle", "neutral-400"):
        return _rgb(pack["dim"])
    hue, step = name.split("-")
    if hue == "neutral":
        return _mix(text, page, int(INK[step]) / 100)
    lean = int((BRAND if hue == "brand" else SCALE)[step])
    own = _rgb(pack["accent" if hue == "brand" else VARIABLE[hue]])
    return _mix(own, text if lean > 0 else page, 1 - abs(lean) / 100)


def _tints() -> dict[str, tuple[str, int, str]]:
    """Every (tint, its opacity, the words' colour), by where it is drawn."""
    found = {}
    badge, box = BADGES.split("{% macro info_box")
    for name, tint, share, words in re.findall(
        r"'(\w+)': 'bg-([a-z]+-\d+)/(\d+) text-([a-z0-9-]+)'", badge
    ):
        found[f"badge {name}"] = (tint, int(share), words)
    for name, tint, share, rest in re.findall(
        r"'(\w+)': \{'bg': 'bg-([a-z]+-\d+)/(\d+)'(.*)\}", box
    ):
        for part, words in re.findall(
            r"'(title|text)_color': 'text-([a-z0-9/-]+)'", rest
        ):
            found[f"box {name} {part}"] = (tint, int(share), words)
    for name, tint, share, words in re.findall(
        r"code\.badge-(\w+)\s*\{ @apply bg-([a-z]+-\d+)/(\d+) text-([a-z]+-\d+) ",
        APP_CSS,
    ):
        found[f"release {name}"] = (tint, int(share), words)
    return found


TINTS = _tints()


def test_every_kind_of_tint_is_read() -> None:
    kinds = [name.split()[0] for name in TINTS]
    assert {k: kinds.count(k) for k in kinds} == {"badge": 7, "box": 12, "release": 6}
    assert SCALE["200"] == "35" and SCALE["500"] == "-10" and BRAND["300"] == "0"


@pytest.mark.parametrize("name", sorted(TINTS))
def test_words_on_a_tint_are_readable_in_every_pack(name: str) -> None:
    tint, share, words = TINTS[name]
    short = []
    for key, pack in PACKS.items():
        raised = _mix(_rgb(pack["text"]), _rgb(pack["bg"]), 0.10)
        for surface in ("bg", "panel"):
            for stripe in (0.0, 0.2):
                under = _mix(raised, _rgb(pack[surface]), stripe)
                ground = _mix(_color(tint, pack), under, share / 100)
                ratio = _contrast(_color(words, pack), ground)
                if ratio < AA:
                    short.append(f"{key} on {surface}, stripe {stripe}: {ratio:.2f}")
    assert not short, short


def test_only_the_dot_of_live_fades() -> None:
    fading = re.findall(r"([^{}]*)\{[^{}]*animation: breathe[^{}]*\}", APP_CSS)
    assert [s.strip() for s in fading] == [
        ':root[data-motion="full"] .live.ok .live-dot'
    ]
