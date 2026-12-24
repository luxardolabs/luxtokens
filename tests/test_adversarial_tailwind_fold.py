"""The built stylesheet's colour check still reads every Tailwind utility now that the theme
packs open app.css.

tailwind.config.js sets `darkMode: ['selector', '[data-scheme="dark"]']`, so Tailwind writes every
`dark:` utility as `.dark\\:x:where([data-scheme=dark],[data-scheme=dark] *)`: a selector naming
data-scheme, as the packs' rules do. Tailwind's default palette (black, slate, ...) is still
generated for any class the content globs name, so a default colour behind `dark:` must be caught
like one without it.
"""

from pathlib import Path

import pytest

from tests import test_theme_packs

# Tailwind 3.4.19's minified output for `dark:bg-black` (default black #000) and `bg-black`.
DARK_BLACK = (
    ".dark\\:bg-black:where([data-scheme=dark],[data-scheme=dark] *)"
    "{--tw-bg-opacity:1;background-color:rgb(0 0 0/var(--tw-bg-opacity,1))}"
)
PLAIN_BLACK = (
    ".bg-black{--tw-bg-opacity:1;background-color:rgb(0 0 0/var(--tw-bg-opacity,1))}"
)


def _with(rule: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built = tmp_path / "app.css"
    built.write_text(test_theme_packs.BUILT_CSS.read_text() + rule)
    monkeypatch.setattr(test_theme_packs, "BUILT_CSS", built)


def test_a_plain_default_colour_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with(PLAIN_BLACK, tmp_path, monkeypatch)
    with pytest.raises(AssertionError):
        test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()


def test_a_default_colour_behind_dark_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with(DARK_BLACK, tmp_path, monkeypatch)
    with pytest.raises(AssertionError):
        test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()
