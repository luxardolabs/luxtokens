"""Adversarial round 3 (LUXTOKENS-74): the pairings the round-2 contrast test does not read, as the
BUILT stylesheet resolves them in all 30 pack/scheme pairs. Each is one the admin pages render:
the badge (a display's current screen, the offered firmware), the zebra table row under the text
it carries, the field labels, the table headings, the field boundaries (non-text, 3:1), and the
component catalogue's info box and file button. The author moves this file into the suite or
deletes it.
"""

import re
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import signed_in_client
from tests.test_adversarial_web_shell_r2 import (
    CSS,
    RGBA,
    _hex,
    _over,
    _prop,
    _resolve,
    _to_hex,
)
from tests.test_theme_packs import PACKS, contrast

MACROS = Path(__file__).resolve().parent.parent / "app" / "templates" / "web" / "macros"
TABLES = (MACROS / "tables.html").read_text()
FORMS = (MACROS / "forms.html").read_text()
BADGES = (MACROS / "badges.html").read_text()


def _sel(cls: str, suffix: str = "") -> str:
    """The built stylesheet's selector for Tailwind class `cls`."""
    return (
        "." + cls.replace(":", "\\:").replace("/", "\\/").replace(".", "\\.") + suffix
    )


def _class(source: str, pattern: str) -> str:
    found = re.search(pattern, source)
    assert found, pattern
    return found.group(1)


# The zebra tint table_row lays under every even row.
ZEBRA = _sel(_class(TABLES, r"index % 2 == 0 %\}(bg-[a-z]+-\d+/\d+)\{"))
# A field's border and fill: the outlined box the text input and the select share (gtm's
# outlined fields; tests/test_field_outline.py pins that both macros draw the same one).
INPUT_BORDER = _sel(
    _class(
        FORMS,
        r'<fieldset class="group block border border-solid (border-[a-z]+-\d+(?:/\d+)?) rounded-lg',
    )
)
INPUT_FILL = _sel(
    _class(
        FORMS,
        r'<fieldset class="group block border border-solid border-\S+ rounded-lg (bg-[a-z]+-\d+(?:/\d+)?) ',
    )
)
SELECT_BORDER = INPUT_BORDER
SELECT_FILL = INPUT_FILL
# badge(…, "brand") and badge(…, "success"), and info_box(variant="brand").
BRAND_BG, BRAND_TEXT = (
    _class(BADGES, r"'brand': '(bg-\S+) (text-\S+)'").split()[0],
    _class(BADGES, r"'brand': 'bg-\S+ (text-\S+)'"),
)
SUCCESS_BG, SUCCESS_TEXT = (
    _class(BADGES, r"'success': '(bg-\S+) text-"),
    _class(BADGES, r"'success': 'bg-\S+ (text-[^']+)'"),
)
INFO_BG = _class(BADGES, r"'brand': \{'bg': '(bg-[^']+)'")
INFO_TEXT = _class(BADGES, r"'brand': \{[^}]*'text_color': '(text-[^']+)'")
# file_input's button, and td_return's positive figure.
FILE_TEXT = _class(FORMS, r"file:(text-[a-z]+-\d+) ")
FILE_BG = _class(FORMS, r"file:(bg-[a-z]+-\d+) ")
RETURN_UP = _class(TABLES, r"value > 0 %\}(text-[a-z]+-\d+)\{")

# (name, text selector, text property, background layers bottom-up over the page, minimum)
PAIRS: list[tuple[str, str, str, list[tuple[str, str]], float]] = [
    # Controls: the round-2 pairings, so a red here is the parser, not the colours.
    ("control: page text", ".text-fg", "color", [], 4.5),
    (
        "control: primary at rest",
        ".text-surface-900",
        "color",
        [(".bg-brand-300", "background-color")],
        4.5,
    ),
    # badge("Current", "brand") on device.html, badge("offered", "brand") on firmware.html; both
    # sit in a data_table row, so on an even row the zebra is under the badge's tint.
    (
        "badge brand, odd row",
        _sel(BRAND_TEXT),
        "color",
        [(_sel(BRAND_BG), "background-color")],
        4.5,
    ),
    (
        "badge brand, even (zebra) row",
        _sel(BRAND_TEXT),
        "color",
        [(ZEBRA, "background-color"), (_sel(BRAND_BG), "background-color")],
        4.5,
    ),
    ("td text on zebra row", ".text-fg", "color", [(ZEBRA, "background-color")], 4.5),
    (
        "dim text on zebra row (.dim 'off', fg-subtle)",
        ".text-fg-subtle",
        "color",
        [(ZEBRA, "background-color")],
        4.5,
    ),
    ("th heading on page", ".text-fg-subtle", "color", [], 4.5),
    ("field label text-neutral-300", ".text-neutral-300", "color", [], 4.5),
    ("field help text-neutral-400", ".text-neutral-400", "color", [], 4.5),
    (
        "select text on its fill",
        ".text-fg",
        "color",
        [(SELECT_FILL, "background-color")],
        4.5,
    ),
    # Non-text: a field's border is its only boundary (its fill is the page).
    (
        "input boundary (non-text)",
        INPUT_BORDER,
        "border-color",
        [(INPUT_FILL, "background-color")],
        3.0,
    ),
    (
        "select/inline_form boundary (non-text)",
        SELECT_BORDER,
        "border-color",
        [(SELECT_FILL, "background-color")],
        3.0,
    ),
    # The component catalogue (/admin/components).
    (
        "badge success",
        _sel(SUCCESS_TEXT),
        "color",
        [(_sel(SUCCESS_BG), "background-color")],
        4.5,
    ),
    (
        "td_return positive on zebra row",
        _sel(RETURN_UP),
        "color",
        [(ZEBRA, "background-color")],
        4.5,
    ),
    (
        "info_box brand body",
        _sel(INFO_TEXT),
        "color",
        [(_sel(INFO_BG), "background-color")],
        4.5,
    ),
    (
        "file_input button",
        _sel("file:" + FILE_TEXT, "::file-selector-button"),
        "color",
        [(_sel("file:" + FILE_BG, "::file-selector-button"), "background-color")],
        4.5,
    ),
]


def _measure(
    pack: dict[str, str], sel: str, prop: str, layers: list[tuple[str, str]]
) -> tuple[float, str, str]:
    under: RGBA = _hex(pack["bg"])
    for layer_sel, layer_prop in layers:
        under = _over(_resolve(_prop(layer_sel, layer_prop), pack), under)
    fg = _to_hex(_over(_resolve(_prop(sel, prop), pack), under))
    bg = _to_hex(under)
    return contrast(fg, bg), fg, bg


@pytest.mark.parametrize("pair", PAIRS, ids=[p[0] for p in PAIRS])
def test_admin_pairing_is_readable_in_every_pack(
    pair: tuple[str, str, str, list[tuple[str, str]], float],
) -> None:
    name, sel, prop, layers, minimum = pair
    failing = []
    for key in sorted(PACKS):
        ratio, fg, bg = _measure(PACKS[key], sel, prop, layers)
        if ratio < minimum:
            failing.append(f"{key[0]}-{key[1]} {ratio:.2f} ({fg} on {bg})")
    assert failing == [], (
        f"{name}: {len(failing)}/{len(PACKS)} below {minimum}:1\n" + "\n".join(failing)
    )


# --- An alert's colour: the claim, install and password pages left `.auth` (LUXTOKENS-74). ---
# input.css colours a bare `.note` --dim (Trends' coverage note); an alert note was --warn only
# under `.auth` (`.auth .note`) or as `.note.warn`. The claim page's wrong-code alert now sits in
# `<main class="wrap">` with class "note": it is drawn as quiet as a footnote.


def _alert_is_warn(html: str) -> tuple[bool, str]:
    alert = re.search(r'<p role="alert" class="([^"]*)"', html)
    assert alert, "no alert on the page"
    classes = alert.group(1).split()
    main = re.search(r'<main class="([^"]*)"', html)
    assert main
    in_auth = "auth" in main.group(1).split()
    detail = f"alert class={alert.group(1)!r}, main class={main.group(1)!r}"
    # The session layer's emitted form marks its alert `session-error`, which input.css draws warn.
    emitted = "session-error" in classes
    return emitted or ("note" in classes and ("warn" in classes or in_auth)), detail


def test_the_built_stylesheet_draws_a_bare_note_dim_and_an_alert_note_warn() -> None:
    # The minifier sorts a rule's selectors.
    assert re.search(r"\.compare,\.note\{[^}]*color:var\(--dim\)", CSS)
    assert re.search(r"\.admin-setup-error\{[^}]*color:var\(--warn\)", CSS)
    assert re.search(r"\.note\.warn\{color:var\(--warn\)\}", CSS)
    assert re.search(r"\.session-error\{[^}]*color:var\(--warn\)", CSS)


async def test_control_the_sign_in_alert_is_drawn_warn() -> None:
    from app.core.rate_limit import limiter
    from app.main import app

    limiter.reset()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        page = await c.post("/login", data={"login": "nobody", "password": "wrong"})
    limiter.reset()
    ok, detail = _alert_is_warn(page.text)
    assert ok, detail


async def test_the_claim_pages_wrong_code_alert_is_drawn_warn(
    db: AsyncSession,
) -> None:
    async with signed_in_client(db) as admin:
        page = await admin.post(
            "/admin/devices/claim/verify", data={"claim_code": "ZZZZZZ"}
        )
    assert page.status_code == 404
    ok, detail = _alert_is_warn(page.text)
    assert ok, detail
