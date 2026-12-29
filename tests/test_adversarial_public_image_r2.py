"""The provenance guard fails on a Makefile with a build that pushes and says nothing of provenance.

buildx attaches its default provenance to such a push, with the private firmware registry in
`resolvedDependencies`. Each case below is such a Makefile; the guard must fail on it.
"""

from pathlib import Path

import pytest

import tests.test_adversarial_public_image as guard

COMMITTED = (guard.ROOT / "Makefile").read_text()


@pytest.mark.parametrize(
    "makefile",
    [
        COMMITTED.replace(" --push --provenance=false", " --push", 1),
        COMMITTED.replace(" --push --provenance=false", " --push"),
        COMMITTED + "\nextra:\n\tdocker buildx build --push -t x .\n",
    ],
    ids=["one push loses the flag", "every push loses it", "a new push without it"],
)
def test_guard_fails_when_a_push_attaches_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, makefile: str
) -> None:
    (tmp_path / "Makefile").write_text(makefile)
    (tmp_path / "Dockerfile").write_text((guard.ROOT / "Dockerfile").read_text())
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    with pytest.raises(AssertionError):
        guard.test_public_release_is_built_without_default_provenance()


def test_guard_passes_on_the_makefile_as_committed() -> None:
    guard.test_public_release_is_built_without_default_provenance()
