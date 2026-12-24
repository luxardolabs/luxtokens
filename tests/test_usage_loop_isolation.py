"""The usage service's background loop never reads a test's database unless the test asks it to
(the `hosts` fixture): every session of a test shares its one connection, and a cycle running
beside a request's own reads would use it twice at once (tests/conftest.py,
`_usage_loop_off_the_test_connection`)."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, signed_in_client


async def test_a_page_s_usage_reads_go_to_a_fake_by_default(db: AsyncSession) -> None:
    async with signed_in_client(db) as client:
        answer = await client.get("/")
        assert answer.status_code == 200
    assert isinstance(core.store, FakeReader)
    assert core.store.sent, "the page's usage read went past the fake"


async def test_the_hosts_fixture_still_reads_the_test_s_database(
    hosts: FakeReader, db: AsyncSession
) -> None:
    assert not isinstance(core.store, FakeReader)
    assert isinstance(core.influx, FakeReader)
