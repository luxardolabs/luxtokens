"""Adversarial round 3: scripts/claude_telemetry.py's round-2 fixes, attacked."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "claude_telemetry.py"
TOKEN = "t" * 40 + "AB12"
ENDPOINT = "https://luxtokens.example.net/api/v1/otlp"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("claude_telemetry_adv3", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ct = _load()


def _ok(endpoint: str, header: str) -> dict[str, str]:
    return {"metrics": "200", "logs": "200"}


@pytest.fixture
def as_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ct, "probe", _ok)


def _token(tmp_path: Path) -> str:
    tok = tmp_path / "t"
    tok.write_text(TOKEN)
    return str(tok)


# --- 1. the managed FOLDER is a symlink ---------------------------------------------------------


def test_control_a_plain_managed_folder_is_opened(
    tmp_path: Path, as_root: None
) -> None:
    path = tmp_path / "claude-code" / "managed-settings.json"
    path.parent.mkdir(mode=0o700)
    assert ct.cmd_set(path, _token(tmp_path), ENDPOINT) == 0
    assert path.parent.stat().st_mode & 0o055 == 0o055


def test_a_symlinked_managed_folder_is_refused_and_its_target_left_alone(
    tmp_path: Path, as_root: None
) -> None:
    """/etc/claude-code -> a private 0700 config folder holding other secrets: refused, and the
    private folder keeps its mode and gets no file."""
    private = tmp_path / "root-config"
    private.mkdir(mode=0o700)
    (private / "other-secret.env").write_text("X=1")
    managed_dir = tmp_path / "claude-code"
    managed_dir.symlink_to(private, target_is_directory=True)
    path = managed_dir / "managed-settings.json"
    with pytest.raises(SystemExit, match="symlink"):
        ct.cmd_set(path, _token(tmp_path), ENDPOINT)
    assert private.stat().st_mode & 0o777 == 0o700
    assert sorted(p.name for p in private.iterdir()) == ["other-secret.env"]


# --- 2. a refused write changes nothing -------------------------------------------------------


def test_a_refused_link_leaves_the_folder_mode_as_it_was(
    tmp_path: Path, as_root: None
) -> None:
    path = tmp_path / "claude-code" / "managed-settings.json"
    path.parent.mkdir(mode=0o700)
    path.symlink_to(tmp_path / "missing" / "managed-settings.json")
    with pytest.raises(SystemExit, match="symlink"):
        ct.cmd_set(path, _token(tmp_path), ENDPOINT)
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert not (tmp_path / "missing").exists()


# --- 3. the file's owner and group are kept ---------------------------------------------------


def test_an_existing_files_owner_and_group_are_kept(
    tmp_path: Path, as_root: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 0640 file owned by a user or group that Claude Code runs as stays theirs: os.replace
    of a root-made temp file would otherwise hand it to root:root."""
    path = tmp_path / "claude-code" / "managed-settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"env": {}}))
    path.chmod(0o640)
    st = path.stat()
    chowned: list[tuple[int, int]] = []
    monkeypatch.setattr(ct.os, "chown", lambda p, uid, gid: chowned.append((uid, gid)))
    assert ct.cmd_set(path, _token(tmp_path), ENDPOINT) == 0
    assert chowned == [(st.st_uid, st.st_gid)]
    assert path.stat().st_mode & 0o777 == 0o640
