"""A field's label (on its box's top line) never wraps: it stays on one line, and the field, and the
box that sizes it, are never narrower than the label. With a wider font (the Mono display setting)
"Night brightness (%)" wrapped in a 9rem field while the row had room. Checked in the stylesheet
the image compiles and in the field library's skin."""

import re
from pathlib import Path

CSS = Path("app/static/css/input.css").read_text()
FORMS = Path("app/templates/web/macros/library/forms.html").read_text()


def skin(part: str) -> list[str]:
    """The classes the field library's skin gives `part`."""
    found = re.search(rf'"{part}": "([^"]*)"', FORMS)
    assert found is not None, part
    return found.group(1).split()


def test_a_label_stays_on_one_line() -> None:
    assert "whitespace-nowrap" in skin("label")


def test_a_field_and_its_box_are_at_least_as_wide_as_its_label() -> None:
    assert "min-w-min" in skin("wrap")
    match = re.search(r"(?m)^:has\(> \.field\)\s*\{([^}]*)\}", CSS)
    assert match is not None and "min-width: min-content" in match.group(1)


def test_no_field_lets_itself_shrink_below_its_label() -> None:
    assert "field" in skin("wrap")
    assert "min-w-0" not in skin("wrap")
