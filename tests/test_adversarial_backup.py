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


def test_the_app_is_not_given_the_backups_keys() -> None:
    """`env_file: [.env]` hands the app every line, so a secret of the backup's alone has to be blanked in
    the app's `environment:`, or come from a file the app does not read."""
    app = SERVICES["app"]
    given = app["environment"]
    leaked = [
        name
        for name in (
            "BACKUP_S3_ACCESS_KEY_ID",
            "BACKUP_S3_SECRET_ACCESS_KEY",
            "BACKUP_SIGNING_KEY",
            "BACKUP_HEARTBEAT_URL",
        )
        if ".env" in app.get("env_file", []) and given.get(name) != ""
    ]
    assert leaked == []
