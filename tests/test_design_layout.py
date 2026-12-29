"""The layout rules of docs/DESIGN.md, held on the templates and the stylesheet.

- §6: every page's top is `page_header` (title, subtitle under it, actions on the right): no page
  writes an `<h1>` of its own.
- §8: a destructive action presses again to confirm (`arm_button`, static/js/arm.js): no form
  confirms with a checkbox named `confirmed`, the button arms before it submits, and the form's
  `confirmed` field is empty until the second press.
- §10: a field's focus mark is inside its box (nothing drawn outside it to crowd its card), and
  the sign-in pages' top space is padding (a margin collapses through <body> and leaves a band).

Bite: write `<h1>` in a page, put `checkbox("confirmed", …)` back on a delete, give
a field's focus an outward `outline-offset`, or set `.wrap.auth`'s top space as a margin, and
the matching test goes red.
"""

import html
import re
from pathlib import Path

import pytest
from jinja2 import UndefinedError

from app.web.templates import templates

APP = Path(__file__).resolve().parents[1] / "app"
PAGES = sorted((APP / "templates" / "web" / "pages").rglob("*.html"))
CSS = (APP / "static" / "css" / "input.css").read_text()
ARM_JS = (APP / "static" / "js" / "arm.js").read_text()


def test_no_page_writes_its_own_title() -> None:
    assert PAGES
    own = [
        f"{p.relative_to(APP)}:{n}"
        for p in PAGES
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if re.search(r"<h1\b", line)
    ]
    assert own == []


def test_page_header_puts_subtitle_under_title_and_actions_on_the_right() -> None:
    source = (
        '{% from "macros/ui.html" import page_header %}'
        '{% call page_header("office", "display AA:BB") %}<a id="edit">Edit</a>{% endcall %}'
    )
    out = templates.env.from_string(source).render()
    text = out.index('class="page-top-text"')
    actions = out.index('class="page-top-actions"')
    assert text < out.index("<h1>office</h1>") < out.index("display AA:BB") < actions
    assert actions < out.index('id="edit"')


def test_page_header_without_actions_draws_no_right_side() -> None:
    out = templates.env.from_string(
        '{% from "macros/ui.html" import page_header %}{{ page_header("claim", "link one") }}'
    ).render()
    assert "page-top-actions" not in out


def test_no_form_confirms_with_a_checkbox() -> None:
    ticked = [
        str(p.relative_to(APP))
        for p in PAGES
        if re.search(r"checkbox\(\s*[\"']confirmed[\"']", p.read_text())
    ]
    assert ticked == []


@pytest.mark.parametrize("page", ["admin/device.html", "admin/playlist.html"])
def test_destructive_actions_press_again_to_confirm(page: str) -> None:
    assert "arm_button(" in (APP / "templates" / "web" / "pages" / page).read_text()


def test_arm_button_arms_before_it_submits_and_starts_unconfirmed() -> None:
    out = html.unescape(
        templates.env.from_string(
            '{% from "macros/buttons.html" import arm_button %}{{ arm_button("Delete display") }}'
        ).render()
    )
    assert re.search(r'<input type="hidden" name="confirmed" value="">', out)
    button = re.search(r"<button\b[^>]*>", out)
    assert (
        button and "data-arm" in button.group(0) and 'type="submit"' in button.group(0)
    )
    assert 'data-arm-label="Press again to confirm"' in button.group(0)


def test_an_unknown_arm_tone_fails_the_render() -> None:
    with pytest.raises(UndefinedError):
        templates.env.from_string(
            '{% from "macros/buttons.html" import arm_button %}{{ arm_button("x", tone="pink") }}'
        ).render()


def test_arm_js_sets_confirmed_only_on_the_second_press_and_fires_once() -> None:
    first = ARM_JS.index('if (!btn.classList.contains("armed"))')
    confirm = ARM_JS.index('field.value = "1"')
    assert first < confirm
    armed_branch = ARM_JS[first:confirm]
    assert "event.preventDefault();" in armed_branch and "return;" in armed_branch
    # A confirmed press disables every armed button before the form goes.
    assert ARM_JS.index("other.disabled = true") < ARM_JS.index("form.submit()")
    assert "setTimeout(() => disarm(btn), ARM_MS)" in ARM_JS


def test_the_base_layout_loads_arm_js() -> None:
    base = (APP / "templates" / "web" / "layouts" / "base.html").read_text()
    assert 'src="/static/js/arm.js' in base


def _rule(selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert match, selector
    return match.group(1)


def test_a_fields_focus_mark_stays_inside_its_box() -> None:
    focus = _rule(
        '.field :is(input, select, textarea):not([type="checkbox"], [type="radio"])'
        ":focus-visible"
    )
    assert "border-color: var(--accent)" in focus
    # The library's 2px outline, drawn over the box's own edge and no further out.
    assert "outline-offset: -2px" in focus


def test_on_a_narrow_screen_the_signed_in_name_gives_way_to_the_pages() -> None:
    narrow = re.search(r"@media \(max-width: 30rem\) \{([^}]*\})\s*\}", CSS)
    assert narrow and re.search(
        r"\.appbar \.account \{\s*display: none;", narrow.group(1)
    )


def test_the_sign_in_pages_top_space_is_padding() -> None:
    wrap = _rule(".wrap.auth")
    assert re.search(r"margin:\s*0 auto", wrap)
    assert re.search(r"padding:\s*9vh", wrap)
