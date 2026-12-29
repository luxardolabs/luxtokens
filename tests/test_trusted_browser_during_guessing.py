"""A browser the sign-in trusts still signs in while its neighbours on the network guess passwords."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from tests.test_adversarial_web_routers_session_router import (
    COOKIE,
    PASSWORD,
    USERNAME,
    _admin,
    _client,
)


@pytest.mark.parametrize("network", ["198.51.100", "192.0.2"])
async def test_a_trusted_browser_signs_in_during_a_guessing_run(
    db: AsyncSession, network: str
) -> None:
    await _admin(db)
    form = {"login": USERNAME, "password": PASSWORD}
    async with _client("192.0.2.50") as owner:
        first = await owner.post("/login", data=form)
        trusted = "; ".join(f"{k}={v}" for k, v in first.cookies.items() if k != COOKIE)
        limiter.reset()
        for host in (11, 12, 13):
            async with _client(f"{network}.{host}") as guesser:
                for n in range(10):
                    await guesser.post(
                        "/login", data={"login": f"nobody{host}-{n}", "password": "x"}
                    )
        owner.cookies.clear()
        again = await owner.post("/login", data=form, headers={"Cookie": trusted})
    assert again.status_code == 303
