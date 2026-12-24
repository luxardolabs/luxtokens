"""The provenance guard fails on a Makefile whose recipes no longer get the export.

Make keeps a name's export flag and takes its last value, so a later
`BUILDX_NO_DEFAULT_ATTESTATIONS := 0`, an `override` of it or an `unexport` of it hands every
`docker buildx build` the default provenance again, with the private firmware registry in
`resolvedDependencies`. Each case below is such a Makefile; the guard must fail on it.
"""

import pytest

import tests.test_adversarial_public_image as guard


@pytest.mark.parametrize(
    "tail",
    [
        "\nBUILDX_NO_DEFAULT_ATTESTATIONS := 0\n",
        "\nunexport BUILDX_NO_DEFAULT_ATTESTATIONS\n",
        "\noverride BUILDX_NO_DEFAULT_ATTESTATIONS := 0\n",
    ],
)
def test_guard_fails_when_the_export_no_longer_reaches_buildx(
    tmp_path, monkeypatch, tail
) -> None:
    makefile = (guard.ROOT / "Makefile").read_text() + tail
    (tmp_path / "Makefile").write_text(makefile)
    (tmp_path / "Dockerfile").write_text((guard.ROOT / "Dockerfile").read_text())
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    with pytest.raises(AssertionError):
        guard.test_public_release_is_built_without_default_provenance()


def test_guard_passes_on_the_makefile_as_committed() -> None:
    guard.test_public_release_is_built_without_default_provenance()
