"""Every text field, dropdown and textarea comes from the field macros (macros/forms.html, the
outlined box with its label in the border), and every call gives it a label (the owner,
2026-12-06: "make sure all of the fields use the template. I still see fields that don't have
labels around the input fields")."""

import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "templates" / "web"
MACROS = TEMPLATES / "macros" / "forms.html"
# Not this app's fields to change:
#   partials/admin_setup_form.html - luxarch's emitted admin-bootstrap-form asset (first-admin
#     setup, shown only while no account exists); its markup is the guard's.
#   partials/session_login_form.html, session_password_form.html - luxarch's emitted session-layer
#     forms (sign-in, password change); their markup is the guard's, drawn as the macro's fields by
#     input.css (.session-login-form, .session-password-form).
OUTSIDE = {
    "partials/admin_setup_form.html",
    "partials/session_login_form.html",
    "partials/session_password_form.html",
}
CONTROL = re.compile(r"<(input|select|textarea)\b([^>]*)>", re.S)
NOT_A_FIELD = re.compile(r'type="(hidden|checkbox|radio|submit|button|file)"')
FIELD_CALL = re.compile(r"\{\{\s*(input|select)\((.*?)\)\s*\}\}", re.S)


def _templates() -> list[Path]:
    return [p for p in TEMPLATES.rglob("*.html") if p != MACROS]


def test_no_template_draws_its_own_field() -> None:
    raw = [
        f"{p.relative_to(TEMPLATES)}: <{m[1]}{m[2][:60]}"
        for p in _templates()
        if str(p.relative_to(TEMPLATES)) not in OUTSIDE
        for m in CONTROL.finditer(p.read_text())
        if not NOT_A_FIELD.search(m[2])
    ]
    assert raw == []


def test_every_field_macro_call_has_a_label() -> None:
    unlabelled = []
    for p in _templates():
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
