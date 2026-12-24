"""The session layer's key check and where a signed-out htmx request is sent back to.

- SECRET_KEY: text only; refused when over half of it is one character, or over two thirds is two,
  though it is long enough, varied enough and no short run repeated.
- A signed-out htmx request returns, after sign-in, to the page htmx names in `HX-Current-URL`
  when that page is on this host; a page on another host, or a URL that cannot be read, sends it
  to the sign-in page with no `next_path`, so a header can never point sign-in elsewhere.

Bite: drop a refusal from `secret_key_problem`, or have `_page_path` take a foreign or unreadable
`HX-Current-URL`'s path, and a test goes red.
"""

from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio

from app.core.session_secret import secret_key_problem
from app.main import app


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", follow_redirects=False
    ) as c:
        yield c


def test_a_key_that_is_not_text_is_refused() -> None:
    assert secret_key_problem(b"x" * 64) == "SECRET_KEY is not text"


def test_a_key_over_half_one_character_is_refused() -> None:
    key = "a" * 21 + "bcdefghijk" + "lmnopqrst"  # 40 characters, 21 of them "a"
    assert secret_key_problem(key) == "SECRET_KEY is more than half one character"


def test_a_key_over_two_thirds_two_characters_is_refused() -> None:
    key = "a" * 14 + "b" * 13 + "cdefghijklmno"  # 40 characters, 27 of them "a" or "b"
    assert (
        secret_key_problem(key) == "SECRET_KEY is more than two thirds two characters"
    )


@pytest.mark.parametrize(
    "current",
    ["https://elsewhere.example/admin/", "http://[::1/admin/", "javascript:alert(1)"],
)
async def test_a_foreign_or_unreadable_page_sends_htmx_to_a_bare_sign_in(
    client: httpx.AsyncClient, current: str
) -> None:
    answer = await client.get(
        "/admin/", headers={"HX-Request": "true", "HX-Current-URL": current}
    )
    assert answer.status_code == 401
    assert answer.headers.get("hx-redirect") == "/login"


async def test_a_page_on_this_host_is_where_htmx_returns(
    client: httpx.AsyncClient,
) -> None:
    answer = await client.get(
        "/panel",
        headers={
            "HX-Request": "true",
            "HX-Current-URL": "http://localhost/trends?range=7d",
        },
    )
    assert answer.status_code == 401
    assert answer.headers.get("hx-redirect") == "/login?next_path=%2Ftrends"
