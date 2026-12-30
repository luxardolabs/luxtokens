"""Breaks found by attacking the off-site backup: a documented command compose refuses, and the backup's
keys handed to the app."""

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
SERVICES: dict[str, Any] = yaml.safe_load((ROOT / "compose.yml").read_text())[
    "services"
]
COMMAND = re.compile(r"docker compose((?: --profile [a-z]+)+) [a-z]")


def _undefined(profiles: set[str]) -> set[str]:
    """The services one enabled by `profiles` depends on and `profiles` leaves out: compose then refuses
    the whole project ("depends on undefined service")."""
    on = {
        name
        for name, body in SERVICES.items()
        if not body.get("profiles") or profiles & set(body["profiles"])
    }
    return {need for name in on for need in SERVICES[name].get("depends_on", {})} - on


def test_the_check_itself_passes_the_public_install() -> None:
    assert _undefined({"prod"}) == set()


def test_every_documented_compose_command_names_profiles_that_resolve() -> None:
    bad = []
    for page in (ROOT / "docs").rglob("*.md"):
        for match in COMMAND.finditer(page.read_text()):
            profiles = set(re.findall(r"--profile ([a-z]+)", match[1]))
            if missing := _undefined(profiles):
                bad.append((page.name, match[0], sorted(missing)))
    assert bad == []


# What the backup reads that is no secret of its own: the database's password is the app's too.
NO_SECRET = {
    "BACKUP_AGE_RECIPIENT",
    "BACKUP_INTERVAL",
    "BACKUP_S3_BUCKET",
    "POSTGRES_PASSWORD",
    "S3_ENDPOINT_URL",
    "S3_REGION",
}


def test_the_app_is_not_given_the_backups_keys() -> None:
    """The app reads the whole .env (`env_file`), so each secret of the backup's alone is blanked in the
    app's `environment:`. A setting added to the backup is taken for a secret until it is named above."""
    read = set(re.findall(r"\$\{(\w+)", str(SERVICES["backup"]["environment"])))
    secrets = read - NO_SECRET
    assert len(secrets) == 4 and read >= NO_SECRET
    given = SERVICES["app"]["environment"]
    assert {name: given.get(name) for name in secrets} == dict.fromkeys(secrets, "")
