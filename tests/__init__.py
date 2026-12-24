"""The suite, one package. Importing it chooses the database, before any app code is imported.

Under `pytest -n` each worker runs on a database of its own, `<db>_gw0`, `<db>_gw1`, ..., which the
test-db-bound block creates and holds the worker to. The app builds its engine from DATABASE__URL when
it is imported, so that setting is pointed at the worker's database here."""

import os

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test"
)


def _worker_url() -> str:
    """This process's database: the worker's own, or the run's one when there are no workers."""
    worker = os.environ.get("PYTEST_XDIST_WORKER", "master")
    if worker == "master":
        return TEST_DATABASE_URL
    base, sep, query = TEST_DATABASE_URL.partition("?")
    return f"{base}_{worker}{sep}{query}"


WORKER_DATABASE_URL = _worker_url()
os.environ["DATABASE__URL"] = WORKER_DATABASE_URL
