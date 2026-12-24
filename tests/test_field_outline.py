"""Every text field and dropdown is one outlined box (the owner, 2026-12-06: "different size input
boxes ... look at how labels are done in gtm where the label sits on the line"): gtm's
outlined_text and outlined_select, a fieldset whose legend carries the label."""

import re
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.web.templates import templates
from tests.conftest import signed_in_client
from tests.test_admin_device import display


def _render(source: str) -> str:
    return templates.env.from_string(
        '{% from "macros/forms.html" import input, select %}' + source
    ).render()


def _classes(html: str, tag: str) -> set[str]:
    found = re.search(rf'<{tag}\b[^>]*class="([^"]*)"', html, re.S)
    assert found, f"no <{tag}> with a class in {html}"
    return set(found[1].split())


def test_a_labelled_field_carries_its_label_in_the_outline() -> None:
    html = _render('{{ input("name", "Name", required=true) }}')
    assert re.search(r'<legend class="[^"]*">\s*<label for="name">Name</label>', html)
    assert "</fieldset>" in html
    assert "border-0" in _classes(html, "input")  # the outline is the border


def test_text_fields_and_dropdowns_share_one_box() -> None:
    text = _render('{{ input("a", "A") }}')
    drop = _render('{{ select("b", [{"value": "x", "label": "X"}], "B") }}')
    assert _classes(text, "fieldset") == _classes(drop, "fieldset")
    shared = {"py-2", "text-sm", "border-0", "bg-surface-900"}
    assert shared <= _classes(text, "input") & _classes(drop, "select")


def test_a_field_without_a_label_is_the_same_box_with_no_legend() -> None:
    html = _render('{{ select("v", [{"value": "x", "label": "X"}]) }}')
    assert "<legend" not in html
    assert "border-neutral-400" in _classes(html, "fieldset")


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
    for field, width in widths.items():
        assert re.search(
            rf'<div class="{width}">\s*<fieldset[^>]*>\s*<legend[^>]*>\s*<label for="{field}"',
            page,
        ), field
    for field in ("brightness_day", "brightness_night"):
        assert re.search(
            rf'<div class="w-36">\s*<fieldset[^>]*>[\s\S]*?for="{field}"', page
        )


INPUT_CSS = (
    Path(__file__).resolve().parent.parent / "app" / "static" / "css" / "input.css"
).read_text()


def test_a_focused_field_shows_one_mark_on_its_box() -> None:
    """One focus mark on a field, on its own box: the box's border turns the accent and doubles
    inside it (docs/DESIGN.md §10), so nothing is drawn outside the box to crowd its card; the
    field inside draws none."""
    html = _render('{{ input("a", "A") }}')
    assert "field-box" in _classes(html, "fieldset")
    assert "focus-within:ring-2" not in _classes(html, "fieldset")
    assert (
        ".field-box:focus-within { outline: none; border-color: var(--accent); "
        "box-shadow: inset 0 0 0 1px var(--accent); }"
    ) in INPUT_CSS
    assert ".field-box :focus-visible { outline: none; }" in INPUT_CSS


def test_a_one_sided_rule_draws_one_side() -> None:
    """Preflight is off, so border-b with border-solid draws all four sides (the release notes'
    heading in a box): the markdown rules set their widths per side."""
    assert "border-b border-solid" not in INPUT_CSS
    assert "border-t border-solid" not in INPUT_CSS
    assert "border-width: 0 0 1px; border-style: solid;" in INPUT_CSS
