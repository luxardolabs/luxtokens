"""Every text field, dropdown and textarea comes from the fleet's field library
(macros/library/forms.html, the outlined box with its label on its line), and every call gives it a label (the owner,
2026-12-06: "make sure all of the fields use the template. I still see fields that don't have
labels around the input fields")."""

import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "templates" / "web"
LIBRARY = TEMPLATES / "macros" / "library"
CONTROL = re.compile(r"<(input|select|textarea)\b([^>]*)>", re.S)
NOT_A_FIELD = re.compile(r'type="(hidden|checkbox|radio|submit|button|file)"')
FIELD_CALL = re.compile(r"\{\{\s*(input|select)\((.*?)\)\s*\}\}", re.S)


def _templates() -> list[Path]:
    return [p for p in TEMPLATES.rglob("*.html") if LIBRARY not in p.parents]


def test_no_template_draws_its_own_field() -> None:
    raw = [
        f"{p.relative_to(TEMPLATES)}: <{m[1]}{m[2][:60]}"
        for p in _templates()
        for m in CONTROL.finditer(p.read_text())
        if not NOT_A_FIELD.search(m[2])
    ]
    assert raw == []


def test_every_field_macro_call_has_a_label() -> None:
    unlabelled = []
    for p in _templates():
        # A `{` inside a call opens an attrs dict, not the end of the call.
        for m in FIELD_CALL.finditer(p.read_text()):
            args = [a.strip() for a in re.split(r",(?![^()\[\]{}]*[)\]}])", m[2])]
            positional = [a for a in args if "=" not in a.split("(")[0]]
            # input(name, label, ...) / select(name, options, label, ...), or label=...
            wanted = 2 if m[1] == "input" else 3
            if len(positional) < wanted and not any(
                a.startswith("label=") for a in args
            ):
                unlabelled.append(f"{p.relative_to(TEMPLATES)}: {m[0][:70]}")
    assert unlabelled == []
