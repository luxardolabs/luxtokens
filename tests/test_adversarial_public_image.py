"""The public image carries no build provenance, so it names neither the private registry nor a checkout.

A multi-platform `docker buildx build --push` (PLATFORMS with two platforms) attaches BuildKit's
default SLSA provenance to the index, and `make release-public` copies that index whole to the
public registry. The provenance lists every base image (`resolvedDependencies`), the firmware stage's
`FROM ${FIRMWARE_IMAGE}` included, so the private registry's host and the operator's checkout path
(`vcs.source`) would reach anyone who reads it with
`docker buildx imagetools inspect <public image> --format '{{json .Provenance}}'`.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _make_value(text: str, name: str) -> str:
    m = re.search(rf"^{name}\s*:?=\s*(.*)$", text, re.M)
    return m.group(1).strip() if m else ""


def test_public_release_is_built_without_default_provenance() -> None:
    makefile = (ROOT / "Makefile").read_text()
    platforms = _make_value(makefile, "PLATFORMS")
    public = _make_value(makefile, "PUBLIC_REGISTRY")
    if not public or "," not in platforms:
        return
    dockerfile = (ROOT / "Dockerfile").read_text()
    private_from = re.search(r"^ARG FIRMWARE_IMAGE=([^/\s]+)/", dockerfile, re.M)
    assert private_from is not None
    # Default attestations off for every build the public copy can come from: make keeps a name's
    # export flag and takes its last value, so the one export is the name's only line (no later
    # assignment, override or unexport of it).
    lines = [
        line.strip()
        for line in makefile.splitlines()
        if "BUILDX_NO_DEFAULT_ATTESTATIONS" in line
        and not line.lstrip().startswith("#")
    ]
    assert len(lines) == 1 and re.fullmatch(
        r"export BUILDX_NO_DEFAULT_ATTESTATIONS\s*:?=\s*1", lines[0]
    ), (
        f"PLATFORMS={platforms} attaches default provenance naming {private_from.group(1)} "
        f"(the firmware stage's base) and the checkout path, and release-public copies it to "
        f"{public}, unless the Makefile's only line for BUILDX_NO_DEFAULT_ATTESTATIONS is "
        f"`export BUILDX_NO_DEFAULT_ATTESTATIONS := 1`; it has {lines}"
    )


def test_an_image_build_is_not_sent_the_machine_s_own_files() -> None:
    """Makefile.local and the hooks' caches name this machine's registry and hosts, and
    `COPY .` would read them."""
    patterns = (ROOT / ".dockerignore").read_text().splitlines()
    assert {"Makefile.local", ".claude/.luxpm-*.json"} <= set(patterns)
