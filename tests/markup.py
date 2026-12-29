"""What a rendered page says, read from its markup: its elements with their attributes and text, a
nav's links, and the controls. A test asks for these instead of matching a control's markup, whose
classes and attribute order are the fleet library's (app/templates/web/macros/library/)."""

from dataclasses import dataclass, field
from html.parser import HTMLParser

VOID = {"br", "circle", "hr", "img", "input", "line", "link", "meta", "path", "rect"}


@dataclass
class Element:
    tag: str
    attrs: dict[str, str]
    text: str = ""
    inside: list[Element] = field(default_factory=list)

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())


@dataclass(frozen=True)
class Link:
    label: str
    url: str
    active: bool


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[Element] = []
        self.open: list[Element] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = Element(tag, {k: v or "" for k, v in attrs}, inside=list(self.open))
        self.elements.append(found)
        if tag not in VOID:
            self.open.append(found)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = Element(tag, {k: v or "" for k, v in attrs}, inside=list(self.open))
        self.elements.append(found)

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.open) - 1, -1, -1):
            if self.open[i].tag == tag:
                del self.open[i:]
                return

    def handle_data(self, data: str) -> None:
        for element in self.open:
            element.text += data


def elements(html: str, tag: str, **attrs: str) -> list[Element]:
    """Every <tag> whose attributes hold `attrs` (`data_arm=""` is data-arm)."""
    reader = _Reader()
    reader.feed(html)
    wanted = {k.rstrip("_").replace("_", "-"): v for k, v in attrs.items()}
    return [
        e
        for e in reader.elements
        if e.tag == tag and all(e.attrs.get(k) == v for k, v in wanted.items())
    ]


def element(html: str, tag: str, **attrs: str) -> Element:
    """The one such element."""
    found = elements(html, tag, **attrs)
    assert len(found) == 1, (tag, attrs, len(found))
    return found[0]


def links(html: str, nav: str) -> list[Link]:
    """The links of the <nav> labelled `nav`, in order; none when the page draws no such nav."""
    return [
        Link(a.text.strip(), a.attrs["href"], a.attrs.get("aria-current") == "page")
        for a in elements(html, "a")
        if any(e.tag == "nav" and e.attrs.get("aria-label") == nav for e in a.inside)
    ]


def ticked(html: str, name: str) -> list[str]:
    """The values of the boxes and radio buttons named `name` that the page draws checked."""
    return [
        e.attrs["value"]
        for e in elements(html, "input", name=name)
        if "checked" in e.attrs
    ]
