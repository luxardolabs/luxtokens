"""The first-party static files, as `make smoke` reads them.

The smoke check fails a static asset whose body holds `<html`: that is how it tells an HTML error
page served in the asset's place from the asset. So no stylesheet or script of the app's own
names the html element with its angle brackets, in a comment or anywhere else.
"""

from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
FIRST_PARTY = sorted(
    p
    for p in STATIC.rglob("*")
    if p.suffix in {".css", ".js"} and "vendor" not in p.relative_to(STATIC).parts
)


def test_there_are_first_party_assets_to_check() -> None:
    names = {p.name for p in FIRST_PARTY}
    assert {"input.css", "themes.css", "display.js"} <= names


@pytest.mark.parametrize("path", FIRST_PARTY, ids=lambda p: str(p.relative_to(STATIC)))
def test_no_asset_reads_as_an_html_page(path: Path) -> None:
    assert "<html" not in path.read_text().lower()
