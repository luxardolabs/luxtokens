"""The built stylesheet's colour check across CSS Color 4: every colour function and system colour
is caught, and a name that only spells a colour (an animation, a grid area, a font, a string) is
not.

Each built fragment below is the css stage's real output (Tailwind 3.4.19 --minify, built in the
luxtokens-css image from this checkout with one probe template added), spliced into the real
build just after the theme packs, where Tailwind's base layer starts.
"""

from pathlib import Path

import pytest

from tests import test_theme_packs

FIRST_TAILWIND_RULE = "*,:after,:before{"


def _check_with(
    rule: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at_end: bool = False
) -> None:
    # A utility lands at the end of the build (a `dark:` one too); a base rule right after the packs.
    built = test_theme_packs.BUILT_CSS.read_text()
    at = len(built) if at_end else built.index(FIRST_TAILWIND_RULE)
    path = tmp_path / "app.css"
    path.write_text(built[:at] + rule + built[at:])
    monkeypatch.setattr(test_theme_packs, "BUILT_CSS", path)
    test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()


def test_the_real_build_passes() -> None:
    test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()


# Controls: what the check does catch, built the same way.
@pytest.mark.parametrize(
    "rule",
    [
        ".\\[color\\:red\\]{color:red}",
        ".stroke-\\[var\\(--x\\2c navy\\)\\]{stroke:var(--x,navy)}",
        ".dark\\:text-\\[tan\\]:where([data-scheme=dark],[data-scheme=dark] *)"
        "{--tw-text-opacity:1;color:rgb(210 180 140/var(--tw-text-opacity,1))}",
        ".bg-\\[oklch\\(60\\%_0\\.2_30\\)\\]{background-color:oklch(60% .2 30)}",
    ],
)
def test_a_colour_is_caught(
    rule: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(AssertionError):
        _check_with(rule, tmp_path, monkeypatch, at_end=True)


# A real colour the check lets through: CSS Color 4 functions COLOR_LITERAL does not list
# (`lab(` is listed but its lookbehind skips `oklab(`), and the system colours, which are
# keywords outside CSS_COLOR_NAMES. Tailwind and the minifier keep each as written.
@pytest.mark.parametrize(
    "rule",
    [
        ".border-\\[oklab\\(0\\.6_0\\.2_0\\.1\\)\\]{border-color:oklab(.6 .2 .1)}",
        ".bg-\\[lch\\(50\\%_80_30\\)\\]{background-color:lch(50% 80 30)}",
        ".text-\\[hwb\\(0_100\\%_0\\%\\)\\]{color:hwb(0 100% 0)}",
        ".fill-\\[color\\(display-p3_1_0_0\\)\\]{fill:color(display-p3 1 0 0)}",
        ".outline-\\[Canvas\\]{outline-color:Canvas}",
        ".decoration-\\[FieldText\\]{text-decoration-color:FieldText}",
    ],
)
def test_a_colour_outside_the_lists_is_caught(
    rule: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(AssertionError):
        _check_with(rule, tmp_path, monkeypatch)


# Correct CSS that paints no colour: an author's name (an animation, a grid area, a font, a
# pseudo-element's text) that happens to spell a colour keyword.
@pytest.mark.parametrize(
    "rule",
    [
        ".\\[animation\\:snow_2s_linear\\]{animation:snow 2s linear}",
        ".\\[grid-area\\:tan\\]{grid-area:tan}",
        ".\\[font-family\\:Navy_Sans\\]{font-family:Navy Sans}",
        ".before\\:content-\\[\\'gold\\'\\]:before{--tw-content:\"gold\";"
        "content:var(--tw-content)}",
    ],
)
def test_a_name_that_spells_a_colour_is_not_a_colour(
    rule: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _check_with(rule, tmp_path, monkeypatch)
