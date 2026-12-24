"""Every dropdown draws as the fleet's select (LUXTOKENS-64; the owner: "a caret shoved into the
bottom right corner"): luxcapital's macro relies on the forms plugin's flat field and centred
chevron, which this app does without, so the stylesheet draws them itself in the theme's
colours."""

import re
from pathlib import Path

INPUT_CSS = (
    Path(__file__).resolve().parent.parent / "app" / "static" / "css" / "input.css"
)


def _select_rule() -> str:
    found = re.search(r"\n  select \{(?P<body>[^}]*)\}", INPUT_CSS.read_text())
    assert found, "input.css has no base rule for select"
    return found["body"]


def test_a_select_drops_the_native_control_for_a_centred_chevron() -> None:
    rule = _select_rule()
    assert "appearance: none;" in rule
    assert re.search(r"background-position:[^;]*\b50%", rule)  # vertically centred
    assert "background-repeat: no-repeat;" in rule


def test_the_chevron_takes_the_theme_colour_and_names_none() -> None:
    rule = _select_rule()
    assert "var(--dim)" in rule
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgb\(|url\(", rule)
