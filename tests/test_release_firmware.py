"""The firmware a release offers reaches its image: `make release` builds the image from a clean
clone of the commit, so the firmware comes from a published image the Dockerfile pins by digest
(`make publish-artifact`), never from a gitignored folder. And the login page escapes a hostile
`next`."""

import re
from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from tests.conftest import ADMIN_LOGIN, signed_in_client

REPO = Path(__file__).resolve().parent.parent
PIN = re.compile(
    r"^ARG FIRMWARE_IMAGE=\S+/luxardolabs/luxtokens-firmware(:\S+)?@sha256:[0-9a-f]{64}$",
    re.M,
)


def test_the_image_takes_its_firmware_from_the_pinned_firmware_image() -> None:
    dockerfile = (REPO / "Dockerfile").read_text()
    assert PIN.search(dockerfile), "ARG FIRMWARE_IMAGE is not pinned by digest"
    assert "FROM ${FIRMWARE_IMAGE} AS firmware" in dockerfile
    assert "COPY --from=firmware /firmware /app/firmware" in dockerfile
    # Only the pinned image carries firmware in: no folder the commit does not hold.
    copies = [
        line
        for line in dockerfile.splitlines()
        if line.startswith("COPY") and "/app/firmware" in line
    ]
    assert copies == ["COPY --from=firmware /firmware /app/firmware"]


def test_the_release_step_publishes_and_pins_before_the_release_commit() -> None:
    skill = (REPO / ".claude/skills/release/SKILL.md").read_text()
    region = skill.split("<!-- --- EDIT THIS: this repo's own release steps -->", 1)[1]
    assert "make publish-artifact" in region
    assert "make firmware-image" not in region
    assert "After step 9, before step 10" in region


async def test_the_login_page_escapes_a_hostile_next(db: AsyncSession) -> None:
    async with signed_in_client(db):
        pass
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        page = await c.get('/login?next_path=/a"><svg/onload=alert(1)>')
        assert page.status_code == 200
        assert "<svg/onload" not in page.text
        username, password = ADMIN_LOGIN
        signed_in = await c.post(
            "/login",
            data={
                "login": username,
                "password": password,
                "next_path": "/%2e%2e/%2F%2Fevil.example",
            },
        )
        assert signed_in.headers["location"] == "/"
