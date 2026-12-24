"""Every response the app sends carries the security headers; the HTML and the probes are never
stored, /static keeps its caching. The Host gate's refusals keep their own headers (control)."""

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security_headers import CSP
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client

PATHS = ["/", "/panel", "/health/live", "/health/ready", "/static/js/popout.js"]


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


@pytest.mark.parametrize("path", PATHS)
async def test_every_response_carries_the_security_headers(
    client: httpx.AsyncClient, reader: FakeReader, path: str
) -> None:
    seed(reader)
    r = await client.get(path)
    assert r.status_code == 200, r.text
    assert r.headers.get("content-security-policy") == CSP
    assert "frame-ancestors 'none'" in CSP
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("referrer-policy") == "strict-origin-when-cross-origin"


@pytest.mark.parametrize("path", ["/", "/panel", "/health/live", "/health/ready"])
async def test_the_html_and_the_probes_are_never_stored(
    client: httpx.AsyncClient, reader: FakeReader, path: str
) -> None:
    seed(reader)
    assert (await client.get(path)).headers.get("cache-control") == "no-store"


async def test_static_files_keep_their_caching(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    r = await client.get("/static/css/themes.css")
    assert r.status_code == 200
    assert "cache-control" not in r.headers and r.headers.get("etag")


async def test_the_page_turns_off_what_the_policy_would_block(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    page = (await client.get("/")).text
    assert '"includeIndicatorStyles":false' in page and '"allowEval":false' in page
    assert "<style" not in page and "<script>" not in page


async def test_control_a_refusal_keeps_its_own_headers(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    r = await client.get("/", headers={"Host": "evil.example"})
    assert r.status_code == 400
    assert r.headers.get("content-security-policy") == (
        "default-src 'none'; frame-ancestors 'none'"
    )
