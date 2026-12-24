"""The browser installer's manifest, in ESP Web Tools' field names
(https://esphome.github.io/esp-web-tools/: "Manifest")."""

from pydantic import BaseModel, Field


class InstallPart(BaseModel):
    """A file ESP Web Tools writes, and the flash offset it goes to."""

    path: str
    offset: int


class InstallBuild(BaseModel):
    """What to flash on one chip family."""

    # ESP Web Tools reads it as chipFamily.
    chip_family: str = Field(serialization_alias="chipFamily")
    parts: list[InstallPart]


class InstallManifest(BaseModel):
    """The manifest an `<esp-web-install-button>` names."""

    name: str
    version: str
    new_install_prompt_erase: bool
    new_install_improv_wait_time: int
    builds: list[InstallBuild]
