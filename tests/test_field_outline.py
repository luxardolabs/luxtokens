"""Every text field and dropdown is one outlined box (the owner, 2026-12-06: "different size input
boxes ... look at how labels are done in gtm where the label sits on the line"): the fleet's field
library (macros/library/forms.html), its skin drawing the label on the box's top line."""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.web.templates import templates
from tests.conftest import signed_in_client
from tests.markup import element
from tests.test_admin_device import display


def _render(source: str) -> str:
    return templates.env.from_string(
        '{% from "macros/library/forms.html" import input, select %}' + source
    ).render()


def test_a_labelled_field_carries_its_label_on_its_outline() -> None:
    html = _render('{{ input("name", "Name", required=true) }}')
    label = element(html, "label", for_="name")
    assert label.text.split() == ["Name", "*"]
    # It sits over the box's top line, on the box's own fill, before the field it names.
    assert {"relative", "z-10", "-mb-1.5", "bg-surface"} <= label.classes
    box = element(html, "input", id="name").classes
    assert {"border", "border-fg-muted", "bg-surface"} <= box
    assert html.index("<label") < html.index("<input")


def test_text_fields_and_dropdowns_share_one_box() -> None:
    text = element(_render('{{ input("a", "A") }}'), "input").classes
    drop = element(
        _render('{{ select("b", [{"value": "x", "label": "X"}], "B") }}'), "select"
    ).classes
    assert text == drop
    assert {"rounded-lg", "border", "text-sm", "bg-surface"} <= text


def test_a_field_without_a_label_is_the_same_box_named_for_a_screen_reader() -> None:
    html = _render('{{ select("v", [{"value": "x", "label": "X"}]) }}')
    assert element(html, "label", for_="v").classes == {"sr-only"}
    assert "border-fg-muted" in element(html, "select").classes


async def test_the_display_edit_page_sizes_each_field_to_what_it_holds(
    db: AsyncSession,
) -> None:
    """The owner: "such a huge amount of space on the drop downs when you don't look at the
    data they contain". A clock, an hour or a brightness is a narrow box; no field is stretched
    across a column of the card. (The scheme is two buttons: tests/test_admin_theme_picker.py.)"""
    async with signed_in_client(db) as admin:
        device_id, _ = await display(admin, db)
        page = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    assert "grid-cols-2" not in page
    # Each narrow box is just wide enough for its longest option ("12-hour (2:30 PM)",
    # "10 PM · 22:00").
    widths = {
        "time_format": "w-52",
        "night_start_hour": "w-44",
        "night_end_hour": "w-44",
    }
    sizes = {**widths, "brightness_day": "w-36", "brightness_night": "w-36"}
    for field, width in sizes.items():
        label = element(page, "label", for_=field)
        # the label's field, and the box the page puts it in
        assert label.inside[-1].classes >= {"field"}, field
        assert label.inside[-2].classes == {width}, field


INPUT_CSS = (
    Path(__file__).resolve().parent.parent / "app" / "static" / "css" / "input.css"
).read_text()


def test_a_focused_field_shows_one_mark_on_its_box() -> None:
    """One focus mark on a field, on its own box: the box's border turns the accent and the
    library's outline is drawn over it (docs/DESIGN.md §10), so nothing is drawn outside the box to
    crowd its card."""
    html = _render('{{ input("a", "A") }}')
    assert not {c for c in element(html, "input").classes if "ring" in c}
    assert (
        '.field :is(input, select, textarea):not([type="checkbox"], [type="radio"])'
        ":focus-visible { border-color: var(--accent); outline-offset: -2px; }"
    ) in INPUT_CSS


def test_a_one_sided_rule_draws_one_side() -> None:
    """The markdown rules set their widths per side, so no heading is drawn in a box."""
    assert "border-b border-solid" not in INPUT_CSS
    assert "border-t border-solid" not in INPUT_CSS
    assert "border-width: 0 0 1px; border-style: solid;" in INPUT_CSS
