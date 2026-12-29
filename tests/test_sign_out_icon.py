"""The top bar's sign-out is an icon button beside the settings gear, drawn like it: an icon,
no visible words, and "Sign out" as its hover title and its accessible name."""

import re
from collections.abc import AsyncIterator
from html.parser import HTMLParser

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from tests.conftest import signed_in_client


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


class Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.text = ""

    def handle_data(self, data: str) -> None:
        self.text += data


def visible_text(html: str) -> str:
    parser = Text()
    parser.feed(html)
    return parser.text.strip()


def sign_out_form(html: str) -> str:
    action = str(app.url_path_for("auth.logout"))
    forms = re.findall(
        rf'<form[^>]*action="{re.escape(action)}"[^>]*>.*?</form>', html, re.S
    )
    assert len(forms) == 1, forms
    return forms[0]


async def test_sign_out_is_an_icon_button_with_a_hover_title(
    admin: httpx.AsyncClient,
) -> None:
    for path in ("/admin/", "/releases"):  # every page is the one layout
        page = await admin.get(path)
        assert page.status_code == 200, (path, page.status_code)
        form = sign_out_form(page.text)
        button = re.search(r"<button\b([^>]*)>(.*)</button>", form, re.S)
        assert button is not None, form
        attrs, inner = button.groups()
        assert 'type="submit"' in attrs
        assert 'title="Sign out"' in attrs
        assert re.search(r'class="[^"]*\bicon-button\b', attrs), attrs
        assert "<svg" in inner
        # Its only words are for a screen reader: they are its name, and are not drawn.
        assert re.search(r'<span class="sr-only">Sign out</span>', inner), inner
        assert visible_text(inner.replace(">Sign out<", "><")) == "", inner
