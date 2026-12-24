"""The built stylesheet's colour check on the minifier's real output: it leaves out the theme
packs at the head of app.css however the minifier (Tailwind 3.4.19 --minify, the css stage) merges
their rules (adjacent rules that share a selector or every declaration build to fewer rules than
themes.css has), and it reads a colour written by name, as an arbitrary value writes it and as the
minifier writes a hex whose name is shorter (#808080 -> grey, #ff0000 -> red).

Each built fragment below is the css stage's real output for that source (built in the
luxtokens-css image from a copy of this checkout with the variant themes.css or template).
"""

from pathlib import Path

import pytest

from tests import test_theme_packs

FIRST_TAILWIND_RULE = "*,:after,:before{"


def _use(
    themes: str, built: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "app.css"
    path.write_text(built)
    monkeypatch.setattr(test_theme_packs, "BUILT_CSS", path)
    monkeypatch.setattr(test_theme_packs, "THEMES_CSS", themes)


def _after_packs(built: str, rule: str) -> str:
    at = built.index(FIRST_TAILWIND_RULE)
    return built[:at] + rule + built[at:]


def test_the_real_build_passes() -> None:
    test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()


def test_a_hex_colour_after_the_packs_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = test_theme_packs.BUILT_CSS.read_text() + ".x{fill:#123456}"
    _use(test_theme_packs.THEMES_CSS, built, tmp_path, monkeypatch)
    with pytest.raises(AssertionError):
        test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()


def test_one_more_pack_rule_one_for_one_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    themes = (
        test_theme_packs.THEMES_CSS + '\n[data-scheme="dark"] { --focus: #ffcc00; }\n'
    )
    built = _after_packs(
        test_theme_packs.BUILT_CSS.read_text(), "[data-scheme=dark]{--focus:#fc0}"
    )
    _use(themes, built, tmp_path, monkeypatch)
    test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()


def test_a_variable_both_schemes_share_written_as_two_rules_is_not_a_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two rules in themes.css with the same declarations: the minifier writes them as one.
    themes = (
        test_theme_packs.THEMES_CSS
        + '\n[data-scheme="dark"] { --focus: #ffcc00; }\n'
        + '[data-scheme="light"] { --focus: #ffcc00; }\n'
    )
    built = _after_packs(
        test_theme_packs.BUILT_CSS.read_text(),
        "[data-scheme=dark],[data-scheme=light]{--focus:#fc0}",
    )
    _use(themes, built, tmp_path, monkeypatch)
    test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()


def test_a_packs_variable_in_a_block_of_its_own_is_not_a_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `--track` for Mono dark in a block right after the pack's own: the minifier folds it in.
    themes = test_theme_packs.THEMES_CSS.replace(
        '[data-theme="mono"][data-scheme="light"] {',
        '[data-theme="mono"][data-scheme="dark"] {\n  --track: #2a2a2a;\n}\n\n'
        '[data-theme="mono"][data-scheme="light"] {',
        1,
    )
    assert themes != test_theme_packs.THEMES_CSS
    end = "color-scheme:dark}"
    built = test_theme_packs.BUILT_CSS.read_text()
    mono = built.index("[data-theme=mono][data-scheme=dark]{")
    close = built.index(end, mono) + len(end) - 1
    built = built[:close] + ";--track:#2a2a2a" + built[close:]
    _use(themes, built, tmp_path, monkeypatch)
    test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()


def test_a_named_colour_from_an_arbitrary_value_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The css stage's output for `class="fill-[red] outline-[teal]"` in a template.
    built = (
        test_theme_packs.BUILT_CSS.read_text()
        + ".fill-\\[red\\]{fill:red}.outline-\\[teal\\]{outline-color:teal}"
    )
    _use(test_theme_packs.THEMES_CSS, built, tmp_path, monkeypatch)
    with pytest.raises(AssertionError):
        test_theme_packs.test_the_built_stylesheet_names_no_color_but_transparent()
