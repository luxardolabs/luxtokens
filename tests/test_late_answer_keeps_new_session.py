"""A request still being answered when the password changes never hands back the ended session's cookie."""

import asyncio
import time as real_time
import types

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.core import session_core_service
from app.services.views.dashboard_view_service import DashboardViewService
from tests.conftest import signed_in_client
from tests.test_adversarial_a4_session import COOKIE, PASSWORD, _client

NEW = "a-new-choice-2026!"


@pytest.mark.parametrize("answers", ["before-the-change", "after-the-change"])
async def test_a_request_in_flight_keeps_the_new_session(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, answers: str
) -> None:
    read = DashboardViewService.panel
    entered, go = asyncio.Event(), asyncio.Event()

    async def slow(*args: object) -> object:
        entered.set()
        await go.wait()
        return await read(*args)

    async with signed_in_client(db) as browser:
        monkeypatch.setattr(DashboardViewService, "panel", staticmethod(slow))
        # Over a minute after the session was last signed, so the gate signs it again.
        monkeypatch.setattr(
            session_core_service,
            "time",
            types.SimpleNamespace(time=lambda: real_time.time() + 61),
        )
        poll = asyncio.create_task(
            browser.get("/panel", headers={"HX-Request": "true"})
        )
        await entered.wait()
        jar = ""
        if answers == "before-the-change":
            go.set()
            jar = (await poll).cookies.get(COOKIE) or ""
        form = {"current_password": PASSWORD, "new_password": NEW}
        changed = await browser.post(
            "/account/password", data=form | {"new_password_confirm": NEW}
        )
        assert changed.status_code == 303
        jar = changed.cookies.get(COOKIE) or jar
        go.set()
        if answers == "after-the-change":
            jar = (await poll).cookies.get(COOKIE) or jar
        async with _client(cookie=jar) as after:
            assert (await after.get("/docs")).status_code == 200
