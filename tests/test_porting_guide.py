"""firmware/d1001/PORTING.md sends another app's agents to this firmware's files by name, so each
file it names is in the repository, and each file of the page framework, the tests' suites and the
tooling is named in it: one missing from it is one they would not copy."""

import re
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIRMWARE = ROOT / "firmware" / "d1001"
GUIDE = (FIRMWARE / "PORTING.md").read_text(encoding="utf-8")
NAMES = set(re.findall(r"`([^`\s]+)`", GUIDE))
FILE = re.compile(r"[\w./-]+\.(h|cpp|yaml|yml|py|js|html|json|csv|md)")
# Made by the build from the web themes, in no commit.
GENERATED = {"host_palette.h"}


def _held(name: str) -> bool:
    """Whether `name`, a path or a bare file name, is a file of the repository."""
    if any(
        (base / name).is_file() for base in (ROOT, FIRMWARE, FIRMWARE / "common/d1001")
    ):
        return True
    return "/" not in name and any(FIRMWARE.glob(f"*/**/{name}"))


def _named(path: Path) -> bool:
    """Whether the guide names a file: by its path, its name, without its suffix, or by a pattern."""
    names = {str(path.relative_to(FIRMWARE)), path.name, path.stem}
    return bool(names & NAMES) or any(fnmatch(path.name, n) for n in NAMES)


def test_every_file_the_guide_names_is_there() -> None:
    files = {n for n in NAMES if FILE.fullmatch(n)}
    assert len(files) > 50, "the guide names its files in backticks"
    assert sorted(n for n in files if not _held(n)) == []


def test_every_framework_file_is_in_the_guide() -> None:
    files = [
        p
        for p in (
            *(FIRMWARE / "common/d1001").iterdir(),
            *(FIRMWARE / "tooling").glob("*.*"),
        )
        if p.is_file() and p.name not in GENERATED
    ]
    assert len(files) > 100
    assert sorted(p.name for p in files if not _named(p)) == []


def test_every_suite_with_a_runner_is_in_the_guide() -> None:
    suites = sorted(p.parent.name for p in (FIRMWARE / "tests").glob("*/run.sh"))
    assert suites
    assert [s for s in suites if f"tests/{s}/" not in NAMES] == []
