"""Adversarial probe, round 2 (LUXTOKENS-135): make screens' email mask, the pinned name column
under the comfortable density, and the screens section of docs/HOSTING.md."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCREENS_JS = (ROOT / "scripts" / "screens" / "screens.js").read_text()
INPUT_CSS = (ROOT / "app" / "static" / "css" / "input.css").read_text()
HOSTING = (ROOT / "docs" / "HOSTING.md").read_text()


def _describe_text(inner_text: str) -> str:
    """screens.js's describe() on an element's text, in the order the file applies the steps."""
    line = next(
        x for x in SCREENS_JS.splitlines() if "el.innerText" in x and "masked(" in x
    )
    pattern = re.search(r"text\.replace\(/(.+)/([a-z]*), \"<email>\"\)", SCREENS_JS)
    assert pattern and "g" in pattern.group(2)
    mask = re.compile(pattern.group(1), re.IGNORECASE if "i" in pattern.group(2) else 0)
    if 'masked((el.innerText || "").slice(0, 60)' in line:
        return mask.sub("<email>", re.sub(r"\s+", " ", inner_text[:60]))
    return re.sub(r"\s+", " ", mask.sub("<email>", inner_text))[:60]


def test_a_finding_never_carries_part_of_an_address_cut_at_sixty_characters() -> None:
    # An address that crosses the 60th character is cut before it is masked: the local part and
    # most of the domain reach the terminal and report.json (probe: mask.js prints
    # 'div "Requests by user over the last seven days, top: owner@exampl"').
    text = "Requests by user over the last seven days, top: owner@example.com"
    found = _describe_text(text)
    assert "owner" not in found, found


def test_an_address_inside_sixty_characters_is_masked() -> None:
    # Control: the round-1 fix holds for an address wholly inside the cut.
    assert _describe_text("green: owner@example.com spent") == "green: <email> spent"


def test_a_dotless_or_url_encoded_address_is_masked() -> None:
    assert (
        _describe_text("by owner@localhost and owner%40example.com")
        == "by <email> and <email>"
    )


def test_the_pinned_name_cell_matches_the_comfortable_sections_panel() -> None:
    # The pinned name cell is painted var(--bg); under the comfortable density a section is
    # var(--panel), so the names sit on a band of the page's colour inside the panel (probe:
    # sticky.js, section rgb(255,255,255) vs pinned cell rgb(251,248,243)).
    pinned = re.search(
        r"\.rows\.breakdown-rows \.row > :first-child \{[^}]*background: (var\(--\w+\))",
        INPUT_CSS,
    )
    assert pinned and pinned.group(1) == "var(--bg)"
    comfortable_section = re.search(
        r':root\[data-density="comfortable"\] \.section \{[^}]*background: (var\(--\w+\))',
        INPUT_CSS,
    )
    assert comfortable_section
    override = re.search(
        r':root\[data-density="comfortable"\][^{]*:first-child[^{]*\{[^}]*background: '
        + re.escape(comfortable_section.group(1)),
        INPUT_CSS,
    )
    assert override, "no comfortable-density background for the pinned name cell"


def _section(doc: str, heading: str) -> str:
    start = doc.index(f"\n## {heading}\n")
    end = doc.find("\n## ", start + 1)
    return doc[start:end]


def test_the_device_frames_bullet_stays_in_its_own_section() -> None:
    # The screens section was inserted between device-frames' bullets: its DEVICE/FW bullet now
    # reads as a rule of make screens.
    assert "DEVICE must be a display's id" in _section(
        HOSTING, "A display's frame timings"
    )
    assert "DEVICE" not in _section(HOSTING, "The web pages at every width")
