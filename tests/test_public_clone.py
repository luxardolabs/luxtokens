"""A clone with no registry holds none of the guards' images: their targets say so and run no container."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("target", ["lint", "mypy", "format", "arch", "audit"])
def test_a_guards_target_says_it_is_skipped_with_no_registry(target: str) -> None:
    makefile = (ROOT / "Makefile").read_text()
    found = re.search(rf"^{target}:.*\n((?:.+\n)+)", makefile, re.MULTILINE)
    assert found
    recipe = re.fullmatch(
        r"ifeq \(\$\(filter /%,\$\((?P<image>LUX\w+_IMAGE)\)\),\)\n"
        r"\t\$\(GUARD_RUN\) \$\((?P=image)\).*\n"
        r"else\n"
        rf'\t@echo "{target} skipped: REGISTRY is not set .*"\n'
        r"endif\n",
        found[1],
    )
    assert recipe, found[1]
    assert re.search(
        rf"^{recipe['image']} +\?= \$\(REGISTRY\)/", makefile, re.MULTILINE
    )


def test_contributing_names_every_skipped_target() -> None:
    told = (ROOT / "CONTRIBUTING.md").read_text()
    assert (
        "With no `REGISTRY` set, `make lint`, `make mypy`, `make format`, `make arch` and `make audit` "
        "say they are skipped, and `make check` stops" in told
    )


def test_a_patch_is_asked_for_checks_a_clone_with_no_registry_passes() -> None:
    told = (ROOT / "CONTRIBUTING.md").read_text()
    asked = re.search(r"A good PR .* passes `(make [\w-]+)`", told)
    assert asked
    assert asked[1] == "make test-fast"
