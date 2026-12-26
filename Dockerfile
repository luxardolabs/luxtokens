# The display firmware this image offers its displays (/app/firmware, FIRMWARE_DIR): a published
# image pinned by digest, rewritten by `make publish-artifact` (docker/firmware/).
ARG FIRMWARE_IMAGE=ghcr.io/luxardolabs/luxtokens-firmware@sha256:ea4f9caf3eeab6df74e1cfa04b417b6d00ff681ede1fa27a147f49b961aff6c4
FROM ${FIRMWARE_IMAGE} AS firmware

# --- Stage 1: export the lock. Poetry lives ONLY here; luxaudit's image leg scans what ships.
# Poetry is installed via pip at a pinned version, never a piped remote installer.
FROM python:3.14-slim AS deps

ENV POETRY_VERSION=2.5.1 \
    POETRY_PLUGIN_EXPORT_VERSION=1.10.0 \
    POETRY_NO_INTERACTION=1

WORKDIR /build
RUN pip install --no-cache-dir "poetry==$POETRY_VERSION" \
        "poetry-plugin-export==$POETRY_PLUGIN_EXPORT_VERSION"
COPY pyproject.toml poetry.lock ./
# Hashed export of the committed lock: the runtime installs exactly what luxaudit scanned.
RUN poetry export --only main -f requirements.txt -o requirements.txt && \
    poetry export --only dev -f requirements.txt -o requirements-test.txt

# luxarch:css-stage asset v2 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit css-stage`.
# ---- css: compile the stylesheet; only its output reaches the app image (luxarch --doc FLEET-BUILD-DEPLOY-STANDARD) ----
# Paste above your app stage, then copy ONLY the output into it:
#   COPY --from=css /build/app/static/css/app.css /app/app/static/css/app.css
# Node, node_modules and the Tailwind toolchain never reach the runtime image.
# APP_DIR is the app's directory WITHIN the build context; unset, it is the context itself. When the
# image builds from a wider context than the app (`-f apps/backend/Dockerfile` from the repo root, to
# vendor a shared package), bind it ONCE above the Dockerfile's first FROM, outside this block:
#   ARG APP_DIR=apps/backend
# The COPY --from line above is unchanged: the stage lays the app directory out at /build either way.
FROM node:24-slim AS css
ARG APP_DIR
WORKDIR /build
COPY ${APP_DIR:-.}/package.json ${APP_DIR:-.}/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ${APP_DIR:-.}/ .
RUN npm run build:css
# ---- end css stage ----

# --- Stage 2: runtime (everything that ships).
FROM python:3.14-slim AS runtime

WORKDIR /app

# `apt-get upgrade` picks up the base image's pending OS security fixes. OS_UPGRADE_DATE (the build's
# UTC date, which the image block passes) is part of this layer's cache key, so it re-runs daily.
ARG OS_UPGRADE_DATE
RUN echo "os upgrade: ${OS_UPGRADE_DATE}" && \
    apt-get update && \
    apt-get upgrade -y && \
    apt-get install -y --no-install-recommends curl tini && \
    rm -rf /var/lib/apt/lists/*

# The runtime user owns nothing: the app has no data directory, and the code stays root-owned.
RUN useradd -m -u 1000 -s /usr/sbin/nologin luxtokens

COPY --from=deps /build/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt && \
    rm /tmp/requirements.txt

# pip is gone from the runtime: nothing runs pip after the build.
RUN python -m pip uninstall -y pip && \
    rm -rf /usr/local/lib/python3.14/site-packages/pip* \
           /usr/local/lib/python3.14/site-packages/setuptools* \
           /usr/local/lib/python3.14/site-packages/pkg_resources

EXPOSE 8000

COPY ./app /app/app
# The guides the Docs page shows (app/services/core/docs_core_service.py reads /app/docs).
COPY ./docs /app/docs
# The stylesheet, compiled by the css stage above (gitignored; never built on the host).
COPY --from=css /build/app/static/css/app.css /app/app/static/css/app.css
# The migration chain: the deploy runs `alembic upgrade head` from /app in a throwaway container of
# this image, before the app restarts on it (DEV_MIGRATE / PROD_MIGRATE).
COPY ./alembic.ini /app/alembic.ini
COPY ./alembic /app/alembic
# The fleet's one healthcheck probe (luxarch --emit healthcheck): standard library only.
COPY ./scripts/healthcheck.py /app/scripts/healthcheck.py
COPY --from=firmware /firmware /app/firmware
# The standard library, the installed packages and the app compiled to bytecode: the base image ships
# the first without it and the runtime user cannot write __pycache__, so without this every process
# the container starts recompiles its imports. A library or package file that does not compile is
# skipped, as pip install does; the app's must compile.
RUN chmod -R a+rX,go-w /app/app /app/scripts /app/alembic /app/alembic.ini /app/docs /app/firmware
RUN python -m compileall -q -j 0 $(python -c 'import sysconfig; p = sysconfig.get_paths(); print(p["stdlib"], p["purelib"])') || true; python -m compileall -q -j 0 /app

ENV PYTHONNOUSERSITE=1

USER luxtokens

ARG BUILD_VERSION=dev
ARG BUILD_TIMESTAMP=unknown
ARG BUILD_COMMIT=unknown

ENV APP_VERSION=${BUILD_VERSION} \
    BUILD_VERSION=${BUILD_VERSION} \
    BUILD_TIMESTAMP=${BUILD_TIMESTAMP} \
    BUILD_COMMIT=${BUILD_COMMIT}

LABEL org.opencontainers.image.title="luxtokens" \
      org.opencontainers.image.description="Live Claude Code usage and spend" \
      org.opencontainers.image.version="${BUILD_VERSION}" \
      org.opencontainers.image.created="${BUILD_TIMESTAMP}" \
      org.opencontainers.image.revision="${BUILD_COMMIT}" \
      org.opencontainers.image.vendor="Luxardo Labs" \
      org.opencontainers.image.source="https://github.com/luxardolabs/luxtokens"

# Readiness through the emitted probe: one raw GET to 127.0.0.1, 2xx or unhealthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-I", "-S", "/app/scripts/healthcheck.py", "http", "/health/ready"]

# uvicorn trusts forwarded headers only from the one proxy in front of it, whose address each
# environment's env file sets through compose. This default trusts loopback alone; never "*".
ENV FORWARDED_ALLOW_IPS="127.0.0.1"

# The app's name, which binds its session key to this app (the session layer's APP_NAME). The same
# in every environment, so the image carries it.
ENV APP_NAME="luxtokens"

# tini is PID 1 and forwards SIGTERM; `-e 143` maps uvicorn's handled SIGTERM to a clean stop.
# The start is the entrypoint module (app/main.py main()): logging set up, then uvicorn with
# log_config=None, so every line, uvicorn's own included, is the fleet's JSON.
CMD ["tini", "-e", "143", "--", "python", "-m", "app.main"]

# --- Stage 3: test — FROM runtime, plus the lock's dev group (hash-verified). Never pushed.
FROM runtime AS test
USER root
COPY --from=deps /build/requirements-test.txt /tmp/requirements-test.txt
RUN python -m ensurepip && \
    python -m pip install --no-cache-dir --require-hashes -r /tmp/requirements-test.txt && \
    rm /tmp/requirements-test.txt
USER luxtokens

# --- Stage 4: production — the default target (last stage), identical to runtime.
FROM runtime AS production
