"""The image's start, `python -m app.main`: the fleet's logging, then uvicorn on the import string
with uvicorn's own log config off (repo.logging_canonical, the entrypoint-module shape)."""

import pytest

import app.main as entry
from app.core.app_logging import scrub


def test_main_sets_up_logging_then_runs_uvicorn_without_its_log_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(
        entry, "configure_logging", lambda **kw: calls.append(("logging", kw))
    )
    monkeypatch.setattr(
        entry.uvicorn, "run", lambda target, **kw: calls.append((target, kw))
    )
    entry.main()
    (first, logging_kw), (target, run_kw) = calls
    assert first == "logging"
    assert logging_kw == {
        "service": "luxtokens",
        "version": entry.settings.build_version,
        "environment": entry.settings.environment,
        # The setup token's line, a WARNING, is written at any LOG_LEVEL.
        "levels": {"app.services.core.admin_bootstrap_core_service": "WARNING"},
        "redact": scrub,  # every line's email addresses masked
    }
    # The app object: one process, so uvicorn runs the app this module built (logging v16).
    assert target is entry.app
    assert run_kw == {
        "host": "0.0.0.0",
        "port": 8000,
        "proxy_headers": True,
        "timeout_graceful_shutdown": 10,
        "log_config": None,
    }
