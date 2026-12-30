"""Round 3 probes of LUXTOKENS-258: the display whose own page `make screens` renders."""

import re
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import signed_in_client

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "screens" / "display.py"


@pytest.mark.parametrize(
    "argv", [pytest.param([], id="control"), pytest.param(["second"], id="second")]
)
async def test_the_display_with_a_report_is_the_one_whose_page_is_rendered(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    """screens.js opens the first edit link on /admin/: that display's page is the one with the
    tiles filled and the battery tile (run.sh, display.py)."""

    @asynccontextmanager
    async def this_session() -> AsyncIterator[AsyncSession]:
        yield db
        await db.flush()

    text = SCRIPT.read_text()
    assert text.rstrip().endswith("asyncio.run(main())")
    names: dict[str, Any] = {}
    exec(compile(text.replace("asyncio.run(main())", ""), str(SCRIPT), "exec"), names)
    names["get_db_context"] = this_session
    monkeypatch.setattr(sys, "argv", ["-", *argv])
    await names["main"]()
    reported = capsys.readouterr().out.split()[0]
    async with signed_in_client(db) as admin:
        page = (await admin.get("/admin/")).text
        first = re.search(r'href="(/admin/devices/[0-9a-f-]{36})/edit"', page)
        assert first
        own = (await admin.get(first[1])).text
    assert "4.12 V" in own, "the page rendered is of a display with no report"
    assert first[1].endswith(reported)
