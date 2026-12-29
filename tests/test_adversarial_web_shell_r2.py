"""Adversarial round 2 (LUXTOKENS-74): contrast of the fleet macros the admin pages use, as the
BUILT stylesheet (/app/app/static/css/app.css, compiled by the css stage) resolves them against
every theme pack. Each colour is read from the compiled rule, its color-mix() resolved per CSS
Color 5 (premultiplied srgb), composited over the page (--bg; sections draw no background).

Thresholds: 4.5:1 for the buttons' text-sm/text-xs labels and field text (body-size text;
WCAG large text is 18.66px bold, these are 14px/12px), 3:1 for non-text (focus ring, checkbox).
The author moves this file into the suite or deletes it.
"""

import re
from pathlib import Path

import pytest

from tests.test_theme_packs import PACKS, contrast

BUILT_CSS = Path("/app/app/static/css/app.css")
CSS = BUILT_CSS.read_text()

RGBA = tuple[float, float, float, float]


def _rule(selector: str) -> str:
    """The declarations of the compiled rule whose selector is exactly `selector`."""
    css_sel = re.escape(selector)
    m = re.search(r"(?:^|[},\s])" + css_sel + r"\s*\{([^}]*)\}", CSS)
    assert m, f"no rule {selector!r} in the built stylesheet"
    return m.group(1)


def _prop(selector: str, prop: str) -> str:
    body = _rule(selector)
    m = re.search(r"(?:^|;)\s*" + re.escape(prop) + r"\s*:\s*([^;]+)", body)
    assert m, f"{selector} has no {prop}: {body}"
    return m.group(1).strip()


def _split_top(s: str, sep: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return [p.strip() for p in out if p.strip()]


def _hex(h: str) -> RGBA:
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return (int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255, 1.0)


def _resolve(expr: str, pack: dict[str, str]) -> RGBA:
    expr = expr.strip()
    # Tailwind's opacity: calc(var(--tw-x-opacity) * 100%) at its default 1, or calc(0.5 * 100%).
    expr = re.sub(
        r"calc\(\s*var\(--tw-[a-z-]+(?:,\s*1)?\)\s*\*\s*100%\s*\)", "100%", expr
    )
    expr = re.sub(
        r"calc\(\s*([0-9.]+)\s*\*\s*100%\s*\)",
        lambda m: f"{float(m.group(1)) * 100:g}%",
        expr,
    )
    if expr == "transparent":
        return (0.0, 0.0, 0.0, 0.0)
    if expr.startswith("#"):
        return _hex(expr)
    m = re.fullmatch(r"var\((--[a-z0-9-]+)\)", expr)
    if m and m.group(1).startswith("--color-"):
        # A library colour (input.css :root), itself a pack's variable.
        named = re.search(re.escape(m.group(1)) + r":([^;}]+)", CSS)
        assert named, expr
        return _resolve(named.group(1), pack)
    if m:
        return _resolve(pack[m.group(1)[2:]], pack)
    if expr.startswith("color-mix(") and expr.endswith(")"):
        args = _split_top(expr[len("color-mix(") : -1], ",")
        assert args[0] == "in srgb", expr
        colors, pcts = [], []
        for a in args[1:]:
            parts = _split_top(a, " ")
            if parts[-1].endswith("%") and "(" not in parts[-1]:
                pcts.append(float(parts[-1][:-1]))
                colors.append(" ".join(parts[:-1]))
            else:
                pcts.append(None)
                colors.append(a)
        p1, p2 = pcts
        if p1 is None and p2 is None:
            p1 = p2 = 50.0
        elif p2 is None:
            p2 = 100 - p1
        elif p1 is None:
            p1 = 100 - p2
        total = p1 + p2
        mult = min(total, 100) / 100
        w1, w2 = p1 / total, p2 / total
        c1, c2 = _resolve(colors[0], pack), _resolve(colors[1], pack)
        a = c1[3] * w1 + c2[3] * w2
        if a == 0:
            return (0.0, 0.0, 0.0, 0.0)
        rgb = [(c1[i] * c1[3] * w1 + c2[i] * c2[3] * w2) / a for i in range(3)]
        return (rgb[0], rgb[1], rgb[2], a * mult)
    raise AssertionError(f"cannot resolve {expr!r}")


def _over(fg: RGBA, under: RGBA) -> RGBA:
    a = fg[3]
    return (
        fg[0] * a + under[0] * (1 - a),
        fg[1] * a + under[1] * (1 - a),
        fg[2] * a + under[2] * (1 - a),
        1.0,
    )


def _to_hex(c: RGBA) -> str:
    return "#" + "".join(f"{round(max(0, min(1, v)) * 255):02x}" for v in c[:3])


def _color(selector: str, prop: str, pack: dict[str, str], under: RGBA) -> str:
    return _to_hex(_over(_resolve(_prop(selector, prop), pack), under))


MACROS = Path(__file__).resolve().parent.parent / "app" / "templates" / "web" / "macros"
BUTTONS = (MACROS / "library" / "buttons.html").read_text()
FORMS = (MACROS / "library" / "forms.html").read_text()
# Every button variant of the fleet's library.
USED_VARIANTS = (
    "primary",
    "secondary",
    "success",
    "warning",
    "danger",
    "ghost",
    "link",
)


def _variant(name: str) -> list[str]:
    return _skin(BUTTONS, name)


def _skin(source: str, part: str) -> list[str]:
    """The classes a library file's skin gives `part`."""
    found = re.search(rf'"{re.escape(part)}": "([^"]*)"', source)
    assert found, part
    return found.group(1).split()


def _one(classes: list[str], prefix: str) -> str | None:
    """The one class of `classes` that sets `prefix` (`text-`, `bg-`, `hover:text-`...), as a
    selector of the built stylesheet; None when the classes set none."""
    picks = [
        c
        for c in classes
        if c.startswith(prefix)
        and not c.startswith(prefix + "opacity")
        and c[len(prefix) :][:1].isalpha()
        and not any(
            c[len(prefix) :].startswith(w)
            for w in (
                "xs",
                "sm",
                "base",
                "lg",
                "xl",
                "left",
                "right",
                "center",
                "transparent",
            )
        )
    ]
    assert len(picks) <= 1, (prefix, picks)
    if not picks:
        return None
    sel = "." + picks[0].replace(":", "\\:").replace("/", "\\/").replace(".", "\\.")
    return sel + ":hover" if prefix.startswith("hover:") else sel


def _pairs() -> list[tuple[str, str, str, str | None, float]]:
    pairs: list[tuple[str, str, str, str | None, float]] = [
        ("page text: text-fg on the page", ".text-fg", "color", None, 4.5),
    ]
    for name in USED_VARIANTS:
        classes = _variant(name)
        text, fill = _one(classes, "text-"), _one(classes, "bg-")
        assert text, name
        pairs.append((f"{name} at rest", text, "color", fill, 4.5))
        hover_text, hover_fill = (
            _one(classes, "hover:text-"),
            _one(classes, "hover:bg-"),
        )
        if hover_text or hover_fill:
            pairs.append(
                (
                    f"{name} on hover",
                    hover_text or text,
                    "color",
                    hover_fill or fill,
                    4.5,
                )
            )
    control = _skin(FORMS, "control")
    bg = _one(control, "bg-")
    text = _one(control, "text-")
    assert bg and text
    pairs.append(("field text", text, "color", bg, 4.5))
    placeholder = next(c for c in control if c.startswith("placeholder:"))
    pairs.append(
        (
            "field placeholder",
            "." + placeholder.replace(":", "\\:") + "::placeholder",
            "color",
            bg,
            4.5,
        )
    )
    for part in ("label", "help", "required", "error"):
        color = _one(_skin(FORMS, part), "text-")
        assert color, part
        pairs.append((f"field {part}", color, "color", bg, 4.5))
    pairs.append(
        ("checkbox accent (non-text)", ".accent-accent", "accent-color", bg, 3.0)
    )
    return pairs


PAIRS = _pairs()


def _measure(
    pack_key: tuple[str, str], text_sel: str, prop: str, bg_sel: str | None
) -> tuple[float, str, str]:
    pack = PACKS[pack_key]
    page = _hex(pack["bg"])
    under = (
        page
        if bg_sel is None
        else _over(_resolve(_prop(bg_sel, "background-color"), pack), page)
    )
    fg = _color(text_sel, prop, pack, under)
    bg = _to_hex(under)
    return contrast(fg, bg), fg, bg


@pytest.mark.parametrize("pair", PAIRS, ids=[p[0] for p in PAIRS])
def test_macro_pairing_is_readable_in_every_pack(
    pair: tuple[str, str, str, str | None, float],
) -> None:
    name, text_sel, prop, bg_sel, minimum = pair
    failing = []
    for key in sorted(PACKS):
        ratio, fg, bg = _measure(key, text_sel, prop, bg_sel)
        if ratio < minimum:
            failing.append(f"{key[0]}-{key[1]} {ratio:.2f} ({fg} on {bg})")
    assert failing == [], (
        f"{name}: {len(failing)}/{len(PACKS)} below {minimum}:1\n" + "\n".join(failing)
    )


def test_a_table_row_border_is_drawn() -> None:
    # A data_table row says its border's style itself.
    assert "border-solid" in (MACROS / "tables.html").read_text()
    assert re.search(r"\.border-solid\{border-style:solid\}", CSS)


def test_keyboard_focus_keeps_the_accent_outline() -> None:
    # luxtokens' own `:focus-visible` accent outline (input.css) is the focus mark; a macro that
    # turned outlines off would leave only a faint ring. The accent stands 3:1 from every page.
    assert "outline-none" not in BUTTONS
    assert "outline-none" not in FORMS
    assert re.search(r":focus-visible\{outline:2px solid var\(--accent\)", CSS)
    failing = [
        f"{key[0]}-{key[1]}"
        for key, pack in sorted(PACKS.items())
        if contrast(pack["accent"], pack["bg"]) < 3.0
    ]
    assert failing == []
