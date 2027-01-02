"""The off-site backup (compose's `backup` profile, docker/backup/): it runs only where its profile is
named, asks nothing of a server that does not run it, dumps with the database's own image, and is on
no network the database is not on but its own way out."""

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
COMPOSE: dict[str, Any] = yaml.safe_load((ROOT / "compose.yml").read_text())
SERVICES = COMPOSE["services"]
BACKUP = SERVICES["backup"]
# A setting compose needs to read the file at all: `${NAME:?…}` or `${NAME?…}`.
DEMANDED = re.compile(r"\$\{(\w+):?\?")


def test_only_its_own_profile_starts_it() -> None:
    assert BACKUP["profiles"] == ["backup"]
    makefile = (ROOT / "Makefile").read_text()
    assert re.findall(r"^PROD_PROFILES +:= (.+)$", makefile, re.MULTILINE) == [
        "prod backup"
    ]
    assert [n for n, s in SERVICES.items() if "backup" in s.get("profiles", [])] == [
        "backup"
    ]


def test_a_server_without_it_is_asked_for_nothing_more() -> None:
    """Compose reads every service's settings before it looks at the profiles, so one demanded here
    would stop the public install."""
    asked = set(DEMANDED.findall(str(BACKUP)))
    others = {
        name
        for service, body in SERVICES.items()
        if service != "backup"
        for name in DEMANDED.findall(str(body))
    }
    assert asked <= others
    example = (ROOT / ".env.example").read_text()
    for name in re.findall(r"\$\{(\w+):-", str(BACKUP["environment"])):
        assert re.search(rf"^{name}=", example, re.MULTILINE), name


def test_it_is_offered_to_nobody() -> None:
    """It backs up our own production: no guide but the maintainers' names it, and the example file
    names no bucket of ours."""
    pages = [p for p in (ROOT / "docs").rglob("*.md") if p.name != "HOSTING.md"]
    pages += [ROOT / "README.md", *(ROOT / "app/release_notes").glob("20*.md")]
    assert len(pages) > 40
    offers = re.compile(
        r"profile backup|BACKUP_[A-Z]|ff-site backup|encrypted backup|luxtokens-backup"
    )
    assert [p.name for p in pages if offers.search(p.read_text())] == []
    example = (ROOT / ".env.example").read_text()
    assert set(re.findall(r"^(?:BACKUP|S3)_\w+=(.*)$", example, re.MULTILINE)) == {""}


def test_no_image_goes_to_the_public_registry_while_it_would_go_too() -> None:
    """The image block copies every image of IMAGES there, so the goal's first step refuses for as long
    as the backup is one of them (the test image has no make to run it with)."""
    makefile = (ROOT / "Makefile").read_text()
    assert re.findall(r"^IMAGES +:= (.+)$", makefile, re.MULTILINE) == ["app backup"]
    assert "\nrelease-public: public-copy-held\n" in makefile
    step = re.search(r"^public-copy-held:\n\t(.+)\n(?!\t)", makefile, re.MULTILINE)
    assert step is not None
    assert step[1].startswith('@echo "REFUSING: ') and step[1].endswith('"; exit 1')


def test_it_dumps_with_the_databases_own_image() -> None:
    dockerfile = (ROOT / "docker/backup/Dockerfile").read_text()
    assert re.findall(r"^FROM (\S+)", dockerfile, re.MULTILINE) == [
        SERVICES["db"]["image"]
    ]


def test_it_carries_no_helper_it_does_not_run() -> None:
    """The database image's Go helpers fail the release's vulnerability scan, and only the database's
    own entrypoint runs them."""
    helpers = ("gosu", "timescaledb-tune", "timescaledb-parallel-copy")
    removed = re.search(
        r"^RUN rm (.+)$",
        (ROOT / "docker/backup/Dockerfile").read_text(),
        re.MULTILINE,
    )
    assert removed is not None
    assert set(removed[1].split()) == {f"/usr/local/bin/{h}" for h in helpers}
    script = (ROOT / "scripts/backup.sh").read_text()
    assert not [h for h in helpers if h in script]


def test_it_runs_as_the_images_own_user_on_a_read_only_root() -> None:
    dockerfile = (ROOT / "docker/backup/Dockerfile").read_text()
    assert re.findall(r"^USER (\S+)", dockerfile, re.MULTILINE) == ["postgres"]
    assert BACKUP["read_only"] is True
    assert BACKUP["security_opt"] == ["no-new-privileges:true"]


def test_it_reaches_the_database_and_its_bucket_and_nothing_else() -> None:
    assert set(BACKUP["networks"]) == {"backend", "backup_egress"}
    joined = [
        n for n, s in SERVICES.items() if "backup_egress" in s.get("networks", {})
    ]
    assert joined == ["backup"]
    assert "backup_egress" not in SERVICES["db"]["networks"]
    assert "ports" not in BACKUP
    networks = COMPOSE["networks"]
    assert networks["backend"] == {"internal": True}
    # Made by compose itself: one that must exist already would stop the service from starting.
    assert not networks["backup_egress"]
    assert "external" not in COMPOSE["volumes"]["luxtokens_backups"]
    assert BACKUP["environment"]["PGHOST"] == SERVICES["db"]["container_name"]
