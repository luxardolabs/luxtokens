"""A field's label (the legend in its outline) never wraps: it stays on one line, and the field,
and the box that sizes it, are never narrower than the label. With a wider font (the Mono display
setting) "Night brightness (%)" wrapped in a 9rem field while the row had room. Checked in the
stylesheet the image compiles and in the field macros."""

import re
from pathlib import Path

CSS = Path("app/static/css/input.css").read_text()
FORMS = Path("app/templates/web/macros/forms.html").read_text()


def rule(selector: str) -> str:
    match = re.search(rf"(?m)^{re.escape(selector)}\s*\{{([^}}]*)\}}", CSS)
    assert match is not None, selector
    return match.group(1)


def test_a_label_stays_on_one_line() -> None:
    assert "white-space: nowrap" in rule(".field-box > legend")


def test_a_field_and_its_box_are_at_least_as_wide_as_its_label() -> None:
    assert "min-width: min-content" in rule(".field-box")
    assert "min-width: min-content" in rule(":has(> .field-box)")


def test_no_field_lets_itself_shrink_below_its_label() -> None:
    boxes = re.findall(r'<fieldset class="([^"]*field-box[^"]*)"', FORMS)
    assert boxes, "the field macros draw a fieldset.field-box"
    for classes in boxes:
        assert "min-w-0" not in classes.split(), classes
