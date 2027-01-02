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
    """It backs up our own production: the public guides leave it out, the example file names no bucket
    of ours, and the goals that publish to the public registry see the app's image alone."""
    for guide in ("docs/deployment/upgrading.md", "docs/reference/settings.md"):
        text = (ROOT / guide).read_text()
        assert not re.findall(r"profile backup|BACKUP_|ff-site backup", text), guide
    example = (ROOT / ".env.example").read_text()
    assert set(re.findall(r"^(?:BACKUP|S3)_\w+=(.*)$", example, re.MULTILINE)) == {""}
    makefile = (ROOT / "Makefile").read_text()
    assert re.findall(r"^IMAGES +:= (.+)$", makefile, re.MULTILINE) == [
        "app $(if $(filter release-public gh-release,$(MAKECMDGOALS)),,backup)"
    ]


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
