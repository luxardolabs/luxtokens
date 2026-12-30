# Contributing to LuxTokens

LuxTokens is released as an open-source give-back. Contributions are welcome but not expected, and they aren't actively solicited. This file exists mainly so anyone who finds the tool useful can run its checks locally and understand how it's put together before changing it.

If you do send a patch: fork, branch, open a PR. A good PR is small, focused, has a clear description of what changed and why, keeps the existing layering (below), and passes `make test-fast`. That's it — no templates to fill out.

______________________________________________________________________

## Development Setup

### Prerequisites

- **Docker** — everything (build, lint, tests, the rendered page checks) runs in containers, so you don't need host Python or Poetry.
- **Git** and **GNU make**.
- The app targets **Python 3.14** (`^3.14` in `pyproject.toml`), inside its image.

### Clone

```bash
git clone https://github.com/luxardolabs/luxtokens.git
cd luxtokens
cp Makefile.local.example Makefile.local   # your registry, dev domain and prod host; gitignored
```

`Makefile.local` holds what is particular to your machines (`REGISTRY`, `DEV_DOMAIN`, `PROD_NODE`, `PROD_DIR`, `PROD_DOMAIN`).

The checks below run the fleet's guard images (luxlint, luxarch and luxaudit), which are internal tooling pulled from `REGISTRY`, not published images. With no `REGISTRY` set, `make lint`, `make mypy`, `make format`, `make arch` and `make audit` say they are skipped, and `make check` stops, because it needs them. `make test-fast` runs the whole suite and passes there, reading the committed `test-suite.pytest.ini`; `make test` runs it too, then fails, because its coverage check needs luxlint.

### Tests, lint, and the full check

```bash
make test        # the whole suite against an isolated TimescaleDB, started and removed for the run
make test-fast   # the whole suite, with no coverage check
make test-one FILES=tests/test_trends.py   # one file
make lint        # ruff, and eslint for the browser scripts
make mypy        # types
make format      # ruff fix and format (writes the changes back to the tree)
make arch        # the architecture rules (luxarch)
make screens     # every web page rendered at a phone's, a narrow window's and a desktop's width
make check       # the gate: lint, mypy, the suite, the database and API checks, arch, the dependency audit and the secrets scan
```

The front end's CSS is compiled by Tailwind in the image; `make css-watch` rebuilds `app/static/css/app.css` while you edit templates.

### Database migrations

The schema is Alembic's, in `alembic/versions/` (`NNN_<slug>.py`). `alembic upgrade head` builds every database, the test suite's included; the deploy migrates, the app's start never does. Two TimescaleDB hypertables, `claude_metric` and `claude_event`, hold the usage; a change to a column's type there needs every compressed chunk decompressed first.

### The display firmware

`firmware/d1001/` is the ESPHome firmware for the Seeed reTerminal D1001 desk display, with its own Makefile and C++ tests (`docs/adrs/002-d1001-screens-own-design.md` and `003-d1001-draw-once-animate-cheap.md` decide how it draws). `make firmware-release` builds it for the current commit.

______________________________________________________________________

## Coding Standards

Linting, formatting and types are enforced by `make lint`, `make format` and `make mypy`. Type hints are required; line length and quote style are whatever ruff is configured for — run `make format` and don't fight it.

### Layered architecture

The app is split into layers, and `make arch` enforces the boundaries:

```
router  →  view service  →  core service  →  crud  →  models
```

- **Web routers** (`app/web/routers/`) go through **view services** (`app/services/views/`), which build the pages.
- **JSON API routers** (`app/api/v1/routers/`) go through **core services** (`app/services/core/`), which hold the logic and know nothing of HTTP.
- **CRUD** (`app/crud/`) is the only layer that talks to the database.
- **Models** (`app/models/`) are SQLAlchemy definitions only; **schemas** (`app/schemas/`) validate what the API takes and returns.

Each file's suffix names its layer: `{x}_model.py`, `{x}_schema.py`, `{x}_crud.py`, `{x}_core_service.py`, `{x}_view_service.py`, `{x}_router.py`.

### Other conventions

- **Time is UTC** at every layer, tz-aware; the display zone (`DEFAULT_TIMEZONE`) is applied only when a page or a display draws it.
- **Metric points are deltas**: always summed over a window, never the last one taken.
- **Colours are theme variables** (`app/static/css/themes.css`); a template or stylesheet names none. `tests/test_theme_packs.py` checks every pack's contrast.
- **Web pages follow `docs/DESIGN.md`**, and `make screens` checks them rendered.
- **Comments state what the code does and why**; the history of a change goes in its commit message.
- **Logs never carry an email address**: every entry point masks them (`app/core/app_logging.py`).
- **Security**: validate input with Pydantic schemas; let the ORM parameterise queries (never build SQL from strings); never log a token or a key.

______________________________________________________________________

## Contributing and Licensing

LuxTokens is licensed under AGPLv3, and contributions follow the standard inbound = outbound model: **by submitting a pull request, you license your contribution under AGPLv3** — the same license as the rest of the project. You keep the copyright to your own work and you're credited in the git history.

There's **no CLA** to sign, and no dual-licensing or commercial-licensing program — LuxTokens is a give-back to the open-source community.
