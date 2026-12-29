"""The theme packs and the display settings menu.

Every pack in app/static/css/themes.css has a dark and a light scheme, each defining every color
the page draws. Each is held to the same bar: text at AAA contrast (7:1) on the page and on the
menu's surface, labels, figures and model names at AA (4.5:1), chart fills at the 3:1 non-text
minimum, and the four model colors told apart by a reader with each kind of color blindness
(Machado et al. 2009, full severity: at least ΔE 12 between any two). The second accent and the
four metric colors are text too (4.5:1), and the metric colors and the accent (spend's color)
stay at least ΔE 12 apart, since each names a different figure. The heat scale runs in order:
each shade a clear step (1.2x luminance) past the one before, the faintest still visible on the
page. The theme lists in display.js, the stylesheet and the menu name the same packs, and
the stylesheet's source (input.css) names no color.
"""

import itertools
import math
import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client
from tests.markup import elements

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
THEMES_CSS = (STATIC / "css" / "themes.css").read_text()
APP_CSS = (STATIC / "css" / "input.css").read_text()
DISPLAY_JS = (STATIC / "js" / "display.js").read_text()

COLORS = (
    "bg",
    "panel",
    "line",
    "text",
    "dim",
    "accent",
    "ok",
    "warn",
    "seg-1",
    "seg-2",
    "seg-3",
    "seg-4",
    "m-1",
    "m-2",
    "m-3",
    "m-4",
    "m-5",
    "accent-2",
    "c-tokens",
    "c-sessions",
    "c-lines",
    "c-commits",
    "h1",
    "h2",
    "h3",
    "h4",
)
METRIC_COLORS = ("accent", "c-tokens", "c-sessions", "c-lines", "c-commits")
HEAT = ("h1", "h2", "h3", "h4")
MODEL_COLORS = ("m-1", "m-2", "m-3", "m-4")
# The contrast each color needs against the page (--bg) and the menu's surface (--panel).
NEEDS = {
    "text": 7.0,
    "dim": 4.5,
    "accent": 4.5,
    "accent-2": 4.5,
    **dict.fromkeys(METRIC_COLORS, 4.5),
    "ok": 4.5,
    "warn": 4.5,
    **dict.fromkeys(("m-1", "m-2", "m-3", "m-4", "m-5"), 4.5),
    **dict.fromkeys(("seg-1", "seg-2", "seg-3", "seg-4"), 3.0),
}
MIN_MODEL_DELTA_E = 12.0
# Linear-RGB simulation matrices for full protanopia, deuteranopia and tritanopia.
CVD = {
    "protan": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
    "deutan": (
        (0.367322, 0.860646, -0.227968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
    "tritan": (
        (1.255528, -0.076749, -0.178779),
        (-0.078411, 0.930809, 0.147602),
        (0.004733, 0.691367, 0.303900),
    ),
}

_BLOCK = re.compile(
    r'\[data-theme="([a-z]+)"\]\[data-scheme="(dark|light)"\]\s*\{([^}]*)\}'
)
_VAR = re.compile(r"--([a-z0-9-]+):\s*([^;]+);")


def _packs() -> dict[tuple[str, str], dict[str, str]]:
    return {
        (name, scheme): dict(_VAR.findall(body))
        for name, scheme, body in _BLOCK.findall(THEMES_CSS)
    }


PACKS = _packs()
THEMES = sorted({name for name, _ in PACKS})


def _linear(hex_color: str) -> tuple[float, float, float]:
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    )
    return r, g, b


def _luminance(hex_color: str) -> float:
    r, g, b = _linear(hex_color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _lab(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    r, g, b = rgb
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def seen_as(hex_color: str, kind: str | None) -> tuple[float, float, float]:
    """The color in CIELAB as a reader with `kind` of color blindness sees it (None: typical)."""
    rgb = _linear(hex_color)
    if kind is not None:
        m = CVD[kind]
        r, g, b = (
            max(0.0, min(1.0, sum(m[i][j] * rgb[j] for j in range(3))))
            for i in range(3)
        )
        rgb = (r, g, b)
    return _lab(rgb)


def test_every_pack_has_both_schemes_and_every_color() -> None:
    assert len(THEMES) == 15
    for name in THEMES:
        for scheme in ("dark", "light"):
            pack = PACKS[(name, scheme)]
            assert set(COLORS) <= set(pack), (name, scheme, set(COLORS) - set(pack))
            for key in COLORS:
                assert re.fullmatch(r"#[0-9a-f]{6}", pack[key]), (name, scheme, key)
            assert "shadow" in pack, (name, scheme)


@pytest.mark.parametrize("pack", sorted(PACKS), ids=lambda p: f"{p[0]}-{p[1]}")
def test_every_color_is_readable_on_the_page_and_the_menu(
    pack: tuple[str, str],
) -> None:
    colors = PACKS[pack]
    needs = dict(NEEDS)
    if pack[0] == "contrast":
        needs["dim"] = 7.0  # the high-contrast pack holds its secondary text to AAA too
    short = [
        f"{key} on {surface}: {contrast(colors[key], colors[surface]):.2f} < {need}"
        for key, need in needs.items()
        for surface in ("bg", "panel")
        if contrast(colors[key], colors[surface]) < need
    ]
    assert not short, short


@pytest.mark.parametrize("pack", sorted(PACKS), ids=lambda p: f"{p[0]}-{p[1]}")
def test_each_metric_has_its_own_color(pack: tuple[str, str]) -> None:
    colors = PACKS[pack]
    close = [
        f"{a}/{b}: ΔE {math.dist(seen_as(colors[a], None), seen_as(colors[b], None)):.1f}"
        for a, b in itertools.combinations(METRIC_COLORS, 2)
        if math.dist(seen_as(colors[a], None), seen_as(colors[b], None))
        < MIN_MODEL_DELTA_E
    ]
    assert not close, close


@pytest.mark.parametrize("pack", sorted(PACKS), ids=lambda p: f"{p[0]}-{p[1]}")
def test_the_heat_scale_runs_in_order(pack: tuple[str, str]) -> None:
    colors = PACKS[pack]
    shades = [_luminance(colors[h]) for h in HEAT]
    if pack[1] == "dark":  # faint is dark, strong is bright
        steps = [b / a for a, b in itertools.pairwise(shades)]
    else:
        steps = [a / b for a, b in itertools.pairwise(shades)]
    assert all(step >= 1.2 for step in steps), steps
    assert contrast(colors["h1"], colors["bg"]) >= 1.25


@pytest.mark.parametrize("pack", sorted(PACKS), ids=lambda p: f"{p[0]}-{p[1]}")
def test_the_model_colors_stay_apart_for_color_blind_readers(
    pack: tuple[str, str],
) -> None:
    colors = PACKS[pack]
    close = []
    for kind in (None, "protan", "deutan", "tritan"):
        for a, b in itertools.combinations(MODEL_COLORS, 2):
            delta = math.dist(seen_as(colors[a], kind), seen_as(colors[b], kind))
            if delta < MIN_MODEL_DELTA_E:
                close.append(f"{kind or 'typical'} {a}/{b}: ΔE {delta:.1f}")
    assert not close, close


def test_the_no_script_default_is_ember() -> None:
    # Without display.js the page shows Ember: dark by default, light when the system asks.
    assert ':root, [data-theme="ember"][data-scheme="dark"] {' in THEMES_CSS
    light = PACKS[("ember", "light")]
    media = THEMES_CSS.split("@media (prefers-color-scheme: light) {", 1)[1]
    no_scheme = dict(
        _VAR.findall(media.split(":root:not([data-scheme]) {", 1)[1].split("}", 1)[0])
    )
    assert no_scheme == light


def test_display_js_lists_the_packs_in_the_stylesheet_with_ember_first() -> None:
    found = re.search(r"theme: \[([^\]]*)\]", DISPLAY_JS)
    assert found is not None
    listed = re.findall(r'"([a-z]+)"', found.group(1))
    assert listed[0] == "ember"
    assert sorted(listed) == THEMES


# A color function is found after any non-letter: in a Tailwind arbitrary value it follows `_`
# (`shadow-[0_4px_20px_rgba(...)]`), which a word boundary does not see.
COLOR_LITERAL = re.compile(
    r"#[0-9a-fA-F]{3,8}\b|(?<![A-Za-z-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\("
)
ROOT = STATIC.parent.parent
# CSS's colour keywords (CSS Color 4, the named colours): a colour written by name, as an
# arbitrary value (`fill-[red]`) writes it, and as the minifier writes a hex whose name is
# shorter (`#808080` -> `grey`). transparent, currentColor and inherit name no colour of their own.
CSS_COLOR_NAMES = frozenset(
    [
        "aliceblue",
        "antiquewhite",
        "aqua",
        "aquamarine",
        "azure",
        "beige",
        "bisque",
        "black",
        "blanchedalmond",
        "blue",
        "blueviolet",
        "brown",
        "burlywood",
        "cadetblue",
        "chartreuse",
        "chocolate",
        "coral",
        "cornflowerblue",
        "cornsilk",
        "crimson",
        "cyan",
        "darkblue",
        "darkcyan",
        "darkgoldenrod",
        "darkgray",
        "darkgreen",
        "darkgrey",
        "darkkhaki",
        "darkmagenta",
        "darkolivegreen",
        "darkorange",
        "darkorchid",
        "darkred",
        "darksalmon",
        "darkseagreen",
        "darkslateblue",
        "darkslategray",
        "darkslategrey",
        "darkturquoise",
        "darkviolet",
        "deeppink",
        "deepskyblue",
        "dimgray",
        "dimgrey",
        "dodgerblue",
        "firebrick",
        "floralwhite",
        "forestgreen",
        "fuchsia",
        "gainsboro",
        "ghostwhite",
        "gold",
        "goldenrod",
        "gray",
        "green",
        "greenyellow",
        "grey",
        "honeydew",
        "hotpink",
        "indianred",
        "indigo",
        "ivory",
        "khaki",
        "lavender",
        "lavenderblush",
        "lawngreen",
        "lemonchiffon",
        "lightblue",
        "lightcoral",
        "lightcyan",
        "lightgoldenrodyellow",
        "lightgray",
        "lightgreen",
        "lightgrey",
        "lightpink",
        "lightsalmon",
        "lightseagreen",
        "lightskyblue",
        "lightslategray",
        "lightslategrey",
        "lightsteelblue",
        "lightyellow",
        "lime",
        "limegreen",
        "linen",
        "magenta",
        "maroon",
        "mediumaquamarine",
        "mediumblue",
        "mediumorchid",
        "mediumpurple",
        "mediumseagreen",
        "mediumslateblue",
        "mediumspringgreen",
        "mediumturquoise",
        "mediumvioletred",
        "midnightblue",
        "mintcream",
        "mistyrose",
        "moccasin",
        "navajowhite",
        "navy",
        "oldlace",
        "olive",
        "olivedrab",
        "orange",
        "orangered",
        "orchid",
        "palegoldenrod",
        "palegreen",
        "paleturquoise",
        "palevioletred",
        "papayawhip",
        "peachpuff",
        "peru",
        "pink",
        "plum",
        "powderblue",
        "purple",
        "rebeccapurple",
        "red",
        "rosybrown",
        "royalblue",
        "saddlebrown",
        "salmon",
        "sandybrown",
        "seagreen",
        "seashell",
        "sienna",
        "silver",
        "skyblue",
        "slateblue",
        "slategray",
        "slategrey",
        "snow",
        "springgreen",
        "steelblue",
        "tan",
        "teal",
        "thistle",
        "tomato",
        "turquoise",
        "violet",
        "wheat",
        "white",
        "whitesmoke",
        "yellow",
        "yellowgreen",
    ]
)


# CSS Color 4's system colours: the browser's own, not a pack's.
CSS_SYSTEM_COLORS = frozenset(
    [
        "canvas",
        "canvastext",
        "field",
        "fieldtext",
        "buttonface",
        "buttontext",
        "buttonborder",
        "highlight",
        "highlighttext",
        "mark",
        "marktext",
        "graytext",
        "linktext",
        "visitedtext",
        "activetext",
        "accentcolor",
        "accentcolortext",
        "selecteditem",
        "selecteditemtext",
    ]
)
# The properties a colour is a value of (a custom property can hold one too); a name in any
# other (an animation, a grid area, a font, a string) names no colour.
_COLOR_PROPERTIES = re.compile(
    r"--.*|.*color|fill|stroke|background.*|border.*|outline.*|box-shadow|text-shadow"
    r"|text-decoration|column-rule.*"
)


def named_colors(css: str) -> list[str]:
    """The colour and system-colour keywords in a stylesheet's declarations of a property that
    takes a colour, quoted strings left out."""
    found = []
    for body in re.findall(r"\{([^{}]*)\}", css):
        for declaration in body.split(";"):
            prop, _, value = declaration.partition(":")
            if not _COLOR_PROPERTIES.fullmatch(prop.strip().lower()):
                continue
            value = re.sub(r"\"[^\"]*\"|'[^']*'", "", value).lower()
            found += [
                w
                for w in re.findall(r"[a-z]+", value)
                if w in CSS_COLOR_NAMES or w in CSS_SYSTEM_COLORS
            ]
    return found


def test_app_css_names_no_color() -> None:
    # Every color comes from a theme variable, so every pack and scheme reaches every element.
    assert COLOR_LITERAL.findall(APP_CSS) == []


# The stylesheet the image ships: the css stage compiles it, and the test image (built from the
# runtime stage) holds that very file. The checkout's copy is gitignored and may be stale or absent.
BUILT_CSS = Path("/app/app/static/css/app.css")


def _top_level_rules(css: str) -> list[str]:
    """A stylesheet's top-level rules and at-rule blocks, in order, comments dropped."""
    text = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules, depth, start = [], 0, 0
    for i, char in enumerate(text):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                rules.append(text[start : i + 1].strip())
                start = i + 1
    return rules


# A theme pack's selector: the root, the root with no scheme chosen, or a pack and scheme.
_PACK_SELECTOR = re.compile(
    r":root(?::not\(\[data-scheme\]\))?|(?:\[data-(?:theme|scheme)=[^\]]+\])+"
)


def _is_pack_rule(rule: str) -> bool:
    """A rule of the theme packs: every selector a pack's, or the light fallback's @media block
    holding only such rules."""
    media = re.fullmatch(
        r"@media\s*\(prefers-color-scheme:\s*\w+\)\s*\{(.*)\}", rule, re.S
    )
    if media is not None:
        inner = _top_level_rules(media[1])
        return bool(inner) and all(_is_pack_rule(r) for r in inner)
    selectors = rule.split("{", 1)[0]
    return all(_PACK_SELECTOR.fullmatch(part.strip()) for part in selectors.split(","))


def test_the_built_stylesheet_names_no_color_but_transparent() -> None:
    # Tailwind's defaults (a white ring offset, the forms plugin's fields, black shadows) would
    # paint outside the packs; every one is mapped onto a pack variable in tailwind.config.js.
    # A fully transparent colour paints nothing: `#0000`, which Tailwind's shadow variables start
    # from, and a function whose alpha is 0 (`hsla(0,0%,100%,0)`, a gradient's default end).
    # The packs themselves are the one place a colour is named: input.css imports themes.css
    # first, so the built file opens with its rules (the minifier may merge two of them), every
    # one selecting on data-theme or data-scheme. That head is left out; everything from the first
    # other rule on (Tailwind's, input.css's, a `dark:` utility that selects on data-scheme too)
    # is read, hex, functions and colour names alike.
    built = _top_level_rules(BUILT_CSS.read_text())
    head = 0
    while head < len(built) and _is_pack_rule(built[head]):
        head += 1
    assert head > 0, "the built stylesheet does not open with the theme packs"
    # A transparent colour: an rgba/hsla alpha (the fourth argument, or after the slash) of 0.
    css = re.sub(
        r"(?<![A-Za-z])(?:rgba?|hsla?)\((?:[^(),/]*,){3}\s*0(?:\.0+)?\s*\)"
        r"|(?<![A-Za-z])(?:rgba?|hsla?)\([^()/]*/\s*0(?:\.0+)?\s*\)",
        "",
        "".join(built[head:]),
    )
    literals = [c for c in COLOR_LITERAL.findall(css) if c != "#0000"]
    assert literals == []
    assert named_colors(css) == []


def test_tailwind_and_the_templates_name_no_color() -> None:
    # Tailwind's colors (tailwind.config.js) are the pack's variables, and no template or macro
    # names a color of its own: a fleet macro's glow or fill is the pack's too. The one literal
    # is the browser chrome's theme-color, read before any stylesheet.
    assert COLOR_LITERAL.findall((ROOT / "tailwind.config.js").read_text()) == []
    named = {
        str(p.relative_to(ROOT)): COLOR_LITERAL.findall(p.read_text())
        for p in (ROOT / "app" / "templates" / "web").rglob("*.html")
        if "icons" not in p.parts
    }
    named = {k: v for k, v in named.items() if v}
    assert named == {"app/templates/web/layouts/base.html": ["#0d1014"]}
    # Nor by name, as an arbitrary value (`fill-[red]`, `outline-[teal]`).
    by_name = {
        str(p.relative_to(ROOT)): [
            w
            for w in re.findall(r"-\[([a-z]+)\]", p.read_text().lower())
            if w in CSS_COLOR_NAMES
        ]
        for p in (ROOT / "app" / "templates" / "web").rglob("*.html")
    }
    assert {k: v for k, v in by_name.items() if v} == {}


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


async def test_the_page_offers_every_pack_and_setting(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    r = await client.get("/")
    assert r.status_code == 200
    swatches = elements(r.text, "button", data_display="theme")
    assert sorted(b.attrs["data-value"] for b in swatches) == THEMES
    assert all("swatch" in b.classes for b in swatches)
    for name in THEMES:
        # Each swatch carries its own pack, so it draws itself in that pack's colors.
        assert f'data-value="{name}" data-theme="{name}" data-scheme="dark"' in r.text
    for setting, values in {
        "mode": ("system", "light", "dark"),
        "density": ("compact", "comfortable"),
        "size": ("s", "m", "l", "xl"),
        "font": ("sans", "mono"),
        "finish": ("auto", "flat", "glow"),
        "motion": ("system", "full", "reduced"),
    }.items():
        for value in values:
            assert f'data-display="{setting}" data-value="{value}"' in r.text
            # display.js accepts every value the menu offers.
            assert f'"{value}"' in DISPLAY_JS
    assert "data-display-shuffle" in r.text and "data-display-reset" in r.text


async def test_the_theme_is_set_before_the_first_paint_without_inline_script(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    html = (await client.get("/")).text
    head = html.split("</head>", 1)[0]
    # display.js is a blocking script ahead of the stylesheets, so <html> carries the reader's
    # theme before anything is drawn; every other script stays deferred.
    boot = re.search(r'<script src="/static/js/display\.js\?v=[^"]*"></script>', head)
    assert boot is not None
    assert boot.start() < head.index('rel="stylesheet"')
    # One stylesheet, the Tailwind build's: the theme packs reach it through input.css, which
    # imports them ahead of everything else.
    assert re.findall(r'rel="stylesheet" href="([^"?]*)', head) == [
        "/static/css/app.css"
    ]
    source = (STATIC / "css" / "input.css").read_text()
    assert source.index('@import "./themes.css";') < source.index("@tailwind base;")
    # The Content-Security-Policy allows no inline script or <style>.
    assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) is None
    assert "<style" not in html
