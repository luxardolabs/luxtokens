"""The component catalogue (/admin/components) is a developer's page: shown on every environment
but production, where its tab is gone and the page answers 404. An unset ENVIRONMENT is production."""

from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from tests.conftest import signed_in_client

TAB = 'href="/admin/components"'


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


def test_an_unset_environment_is_production() -> None:
    assert Settings.model_fields["environment"].default == "production"


@pytest.mark.parametrize("environment", ["dev", "development", "test"])
async def test_off_production_the_tab_and_the_page_are_there(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    monkeypatch.setattr(settings, "environment", environment)
    assert TAB in (await admin.get("/admin/")).text
    page = await admin.get("/admin/components")
    assert page.status_code == 200


async def test_on_production_the_tab_is_gone_and_the_page_is_not_found(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "environment", "production")
    index = await admin.get("/admin/")
    assert index.status_code == 200
    assert TAB not in index.text
    assert 'href="/admin/firmware"' in index.text  # the other tabs stay
    page = await admin.get("/admin/components")
    assert page.status_code == 404
    assert "post_button" not in page.text
