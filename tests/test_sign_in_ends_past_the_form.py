"""A sign-in sent to the form from /login/ ends past the form, not on it again."""

from collections.abc import Iterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from tests.test_adversarial_a4_session import BROWSER, _admin, _client, _sign_in


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    """The sign-in limit counts across tests in one process: each starts with none used."""
    limiter.reset()
    yield
    limiter.reset()


@pytest.mark.parametrize("asked", ["/docs", "/login/"])
async def test_a_sign_in_ends_past_the_form(db: AsyncSession, asked: str) -> None:
    await _admin(db)
    async with _client() as c:
        refused = await c.get(asked, headers=BROWSER)
        back = str(httpx.URL(refused.headers["location"]).params.get("next_path", ""))
        signed = await _sign_in(c, back)
        landed = await c.get(
            signed.headers["location"], headers=BROWSER, follow_redirects=True
        )
    assert landed.url.path != "/login"
