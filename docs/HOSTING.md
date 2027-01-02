# Deploying a checkout

How the project builds, deploys and checks luxtokens from a source checkout with `make`: a dev stack and a prod stack, built images, and copying usage between them. To run luxtokens from its public images, read [Installation](deployment/installation.md) instead; none of this is needed.

Two containers, no nginx of its own (`front = "app"`): the app (uvicorn, plain HTTP on 8000) and its database `db`, on the stack's own internal network. The edge in front of it (its address table, its site files and its certificates) is configured in the edge's own repository.

## Names and addresses

| Lane | Host                                 | Name                                    | Edge network address         | Edge          |
| ---- | ------------------------------------ | --------------------------------------- | ---------------------------- | ------------- |
| dev  | the dev host (`DEV_HOST := devhost`) | `https://<SMOKE_DEV_NAME>.<DEV_DOMAIN>` | `dev-edge` 172.30.0.35:8000  | the dev edge  |
| prod | `PROD_NODE`, in `PROD_DIR`           | `PROD_URL`                              | `prod-edge` 172.30.1.35:8000 | the prod edge |

The names, the registry and prod's node are each machine's own: set in its gitignored `Makefile.local` (`REGISTRY`, `DEV_DOMAIN`, `PROD_NODE`, `PROD_DIR`, `PROD_DOMAIN`; `Makefile.local.example` lists them). The worktree hook links the main checkout's copy into every agent worktree.

The edge terminates TLS for the name and proxies plain HTTP to the pinned address. The app trusts `X-Forwarded-*` from the edge's own address only (172.30.0.2 dev, 172.30.1.2 prod), and answers only the names in `ALLOWED_HOSTS`. It reaches its database at 172.28.57.12 on the stack's own `luxtokens_front` network (the app is 172.28.57.11), never by name: any container on an edge could claim a name there.

## Image

`<REGISTRY>/luxardolabs/luxtokens`: dev runs `:sha-<commit>` (pinned into `.env.dev` by `make dev-deploy`), prod runs `:<VERSION>` (CalVer, `make release`). Each image is built for linux/amd64 and linux/arm64 (`PLATFORMS`), and `make release-public` copies each release, rescanned, to `ghcr.io/luxardolabs/luxtokens:<VERSION>` and `:latest` for anyone to pull (refused for now: [Off-site backup](#off-site-backup)). Runs as uid 1000 with tini as PID 1, started as `python -m app.main` (the fleet's JSON logging, then uvicorn with its own log config off); no volumes; about 256 MB is enough.

The database is TimescaleDB's public image, `timescale/timescaledb:2.32.2-pg18` in compose.yml, which the test stack and `make db-verify` run too. Its data lives in the named volume `luxtokens_timescaledb`, mounted at `/var/lib/postgresql` (PostgreSQL 18 keeps its cluster under `/var/lib/postgresql/18/`). It is Alpine: a database made on a Debian PostgreSQL image orders text differently, so it moves by dump and restore, never by a new image on its volume. Back it up with `docker exec luxtokens_db pg_dump -U luxtokens -Fc luxtokens > luxtokens-<date>.dump`. A major PostgreSQL upgrade is `luxarch --playbook postgres-major-upgrade`, never a tag change on the live volume. The app waits for the database at startup (the emitted db-wait, at most 90 s, inside the healthcheck's start period and retries) before anything else starts.

The healthcheck, in the Dockerfile and compose, is the fleet's emitted probe: `python -I -S /app/scripts/healthcheck.py http /health/ready`, one raw GET to 127.0.0.1:8000 with 2 s for the whole exchange. The Host gate passes that probe on `/health/live` and `/health/ready` and paths below them (where no route lives), and refuses it everywhere else. `GET /health/ready` asks two things at once, each within 1.5 s. It pings the database through the app's own session factory (db-wait's `database_ready`), and answers 503 with `Database did not answer`, `Database pool busy` or `Database unavailable` when it is not ready. And it answers 200 only when the page serves live figures: the server at `INFLUX__URL`, when one is set, names itself InfluxDB (its `/ping` sends `X-Influxdb-Version`), and the loop's last cycle read the board's repo breakdown with the 6 h host charts (spend, sessions, ticker and the breakdown from `db`; the host charts from bucket `system`) without a failure. While the page was viewed in the last 10 minutes that board must be current too: under 120 s old, counted from its read, from the viewer's return after 10 quiet minutes or from Chicago midnight, whichever is latest (the read each of those starts has that long to finish), so a store too slow to keep it so is a 503; with nobody viewing, however long ago the cycle was: an idle page reads nothing and stays ready, and a failure that only a read would show (a revoked token) shows at the next view, as a stale page and the next probe's 503. A probe never starts a read. Another breakdown or time frame that fails shows empty and stale on the page and does not change it. Today's cache, latency, tool and hook figures degrade section by section on their own and do not change it: a query of theirs that fails keeps its last good figures until they are 10 minutes old, then shows unavailable, and is read again as soon as the store is back. Nor do its alerts and context chart, read beside the board and shared by every page: one that fails is held 15 s, and shows its last good figures with their time (`as of`), or that it is unavailable.

The page renders from one board: every view it can show (each breakdown with each host time frame), made by one read cycle with one read time. One loop is the page's only reader of `db` and InfluxDB, and runs one cycle at a time: one at startup, then every 15 s while the page was viewed in the last 10 minutes (`KEEP_WARM_S`), and nothing while nobody views it: an idle page reads nothing but the health check's `/ping`, except that a read that failed (as readiness sees it) is retried after 15 s, then 30 s, then every 60 s (`RETRY_MAX_S`) until one succeeds, so an idle page recovers from an outage on its own. A repeated defect (the same type raised at the same line) logs its traceback once, then one line per retry. A viewer coming back wakes the loop, and when the board is older than 15 s that first request waits for the read it woke, at most 2 s (`VIEWER_WAIT_S`); a viewer at Chicago midnight wakes it too. Otherwise a click or refresh never reads: it renders the board, and waits only for the first cycle after startup. A cycle whose base figures fail keeps the whole previous board, marked stale; a breakdown or time frame that fails shows empty in its views, marked stale; a board from yesterday, or 120 s old (`BOARD_MAX_S`), is stale. A readiness probe is answered from the board too, waiting at most 1.5 s (`PROBE_S`) for /ping and, at startup, the first board, both at once, so it stays inside the probe's 2 s; a first board that went without the host charts (over 2 s) is followed by a cycle that waits for them, 15 s later, viewed or not; the loop's failed cycle is the next probe's 503 (after the 5 s readiness window).

## Runtime environment

Kept in `.env.dev` (the dev host's checkout) and `.env.prod` (kept beside the Makefile, installed on `PROD_NODE` as `<PROD_DIR>/.env` by `make prod-deploy`), mode 600, never committed. Every key is in `.env.example` and described in [Settings](reference/settings.md), the backup's in [Off-site backup](#off-site-backup). These differ between the two:

| Key                                              | dev                                                                     | prod                          |
| ------------------------------------------------ | ----------------------------------------------------------------------- | ----------------------------- |
| `TAG`                                            | written by `make dev-deploy`                                            | written by `make prod-deploy` |
| `ENVIRONMENT`                                    | `dev`                                                                   | `production`                  |
| `ALLOWED_HOSTS`                                  | the dev name                                                            | prod's name                   |
| `FORWARDED_ALLOW_IPS`                            | `172.30.0.2`                                                            | set by `compose.yml`          |
| `FIRMWARE_DIR`                                   | the `luxtokens_firmware_dev` volume, filled by `make firmware-dev` only | the image's                   |
| `POSTGRES_PASSWORD`, `OTLP__TOKEN`, `SECRET_KEY` | its own                                                                 | its own                       |

## Claude Code's OTLP intake

Every machine is set up with one command, run from this checkout (it needs ssh to the machine, and asks once for its ssh password if no key is set up, then for its sudo password). On the machine itself use `HOST=local`, which needs no ssh:

```sh
make claude-telemetry HOST=<ssh host>         # e.g. HOST=build-box; HOST=local for this machine
make claude-telemetry-check HOST=<ssh host>   # where that machine sends, tested (no sudo)
make claude-telemetry-hosts                   # every host's last point in prod, last 7 days
```

Then exit each Claude Code session on that machine and resume it (`claude --resume`): Claude Code reads its settings only when it starts.

`set` succeeds when it prints `metrics 200` and `logs 200` and `wrote …`. `401` is a wrong token; `unreachable` means the machine is not on the LAN or the VPN. Either way it changes nothing.

On a machine with no ssh from here, run the script there by hand. That, what it writes and what each variable does are in [Claude Code setup](deployment/claude-code.md).

To change the token: change `OTLP__TOKEN` in `.env.prod`, `make prod-deploy VERSION=<the version prod runs> PROD_MIGRATE=`, then `make claude-telemetry HOST=…` for each host `make claude-telemetry-hosts` lists.

The exporter appends `/v1/metrics` and `/v1/logs`. Each answer is OTLP/HTTP's own: 200 with an ExportServiceResponse (a partial success names the points it did not store: cumulative sums, histograms, points with no time, a value past 1e15, a time before the store's first day or more than a day ahead), 400 for a body that is not OTLP, a gzip body that is not one whole member, or an export past the intake's bounds (50,000 entries, 32 MB of attributes over its rows), 401 without the token, 413 over the size limit, 415 for another Content-Type or Content-Encoding, 429 past the rate limit. A retried export is stored once.

## Copying prod's usage into dev

No Claude Code sends to dev, so dev's store holds only what is copied into it. From the main checkout (where `.env.dev` is):

```
make dev-sync            # the last 7 days
make dev-sync DAYS=29    # 1 to 29
```

- For each table (`claude_metric`, then `claude_event`), dev's app writes the COPY statement for the window (`python -m app.scripts.dev_sync export-sql`), prod's `psql` in `luxtokens_db` on the prod node runs it in a session with `default_transaction_read_only=on`, so the server refuses any write, and dev's app stores the rows (`… import`, which refuses any `ENVIRONMENT` but `dev`).
- A row dev already holds is skipped (the intake's conflict rule, compressed chunks included): a rerun stores nothing twice, and one that failed half-way finishes the rest. Each table prints `read` and `stored`. The import runs with a statement timeout of `DEV_SYNC_TIMEOUT` (1800 s, in the Makefile) in place of the app's 60 s: a month of events takes minutes to store.
- The events' daily rollup is refreshed over the copied days, from the first one's midnight in the rollup's time zone. DAYS stops at 29 so that refresh stays inside the raw events' 30 days.
- The window starts no earlier than the data floor. Prod is only read; the copy crosses ssh to the prod node and to the dev host, about 200 MB of events a day.

## A display's frame timings

Each display sends, with its telemetry, the latest frame timings of every screen it has shown since boot (`page_frames`, docs/API.md). To read them, from the main checkout (where `.env.prod` and `.env.dev` are):

```
make device-frames                                  # prod: every display, the build each runs now
make device-frames DEVICE=<id> FW=<version>         # one display, one firmware version
make device-frames ENV=dev                          # the dev stack
```

- It prints JSON: for each display, its `id`, `name`, the `firmware_version` read, and `screens`, the newest entry of each screen from that version's reports over the last 30 days, each with the `reported_at` of the report that carried it.
- It runs `python -m app.scripts.device_frames` in the stack's app container (`luxtokens_app` on the prod node, over the prod ssh settings; `app-dev` on the dev host), in a transaction the server holds read-only. No secret leaves the node.
- DEVICE must be a display's id (Admin → Displays) and FW a version as the display reports it (`2026.12.14+68e9689`); anything else is refused before anything runs.

## A display's crashes and restarts

Each display names, with its telemetry, why it last restarted (`reset_reason`), and sends its last crash (`crash`, its crash handler's log lines) until a report carrying it is stored (docs/API.md). To read them, from the main checkout:

```
make device-crashes                                 # prod: every display
make device-crashes DEVICE=<id>                     # one display
make device-crashes ENV=dev                         # the dev stack
```

- It prints JSON: for each display, its `id`, `name`, `last_crash` (the newest crash over the last 30 days: its `reported_at`, the `firmware_version` of the report that carried it, and its `lines`; null when there is none), and `boots`, the first report after each of its last 20 starts over the last 30 days, newest first, each with its `reset_reason`, `firmware_version` and `uptime_seconds`. A start is a report whose uptime is no more than the report before it's (two reports of one boot always grow), or whose boot (its time less its uptime) lies more than 15 s after the latest boot before it (allowing for the network's delay): so a display that crashes between two reports, or loops through crashes, shows each start. The first report of the 30 days is a start only when its boot lies inside them.
- A crash's addresses belong to the build that crashed. That is the reporting `firmware_version` unless the crash's lines say "Captured by a different firmware build": the display holds a crash through an update or a rollback, so another build can report it. Then the build that crashed is usually the one that ran before the start in `boots` that followed the crash, though after a rollback the boots alone may not show it.
- It runs `python -m app.scripts.device_crashes` the way `make device-frames` runs its script: in the stack's app container, in a transaction the server holds read-only.
- DEVICE must be a display's id (Admin → Displays); anything else is refused before anything runs.

## The web pages at every width

`make screens` renders every web page, signed in, at a phone's width (402 × 874, in WebKit as an iPhone, once with the default display settings and once with the widest text, mono and extra large), a narrow window's (620 × 1400) and a desktop's (1280 × 900) (in Chromium), and fails when one breaks docs/DESIGN.md §13: anything past the screen's edge, text cut short, text drawn over other text, a phone list that leaves out columns to fit and still scrolls sideways, a row of links that wraps, a row of tiles left half empty, a list row lost to the window on a phone, a heatmap label under 8 px, a page that sent the run to the sign-in form, or, on Today, Trends and Insights, a first section whose down arrow does not swap it with the second alone, or a Reset order that does not put them back, or, on Servers, a pin or a name that does not act in place, or a refresh that cuts the search being typed or takes a pin back. The browsers open the app as https://localhost, every request answered from the app by the run itself, so they keep the `__Host-` session cookie as a phone does.

```
make screens                 # with dev's last 7 days of usage and one display
make screens DAYS=0          # with no data and no display (empty states)
```

`make docs-pictures` draws the pictures of the web pages for the guides, on usage made up by `scripts/screens/demo.py` rather than anyone's own: six pages, Today in every theme pack, and Today on a phone. The PNGs land in `.screens/pictures`, and `scripts/screens/docs_images.sh` makes `docs/images/web` of them (it needs ImageMagick). The same run saves what the server answers a display on that usage into `firmware/d1001/sample`, which the display's simulator draws. Which hours of the week the made-up team spends in, and how unevenly, follow `scripts/screens/shape.json`: four real weeks' totals as proportions, with no session, day or amount in them (`make docs-shape SHAPE_FIRST=<a Saturday>` takes them from dev again). Look at the pictures before they are committed.

`make docs-display` draws the display's half into `docs/images/display`: its committed screenshots, TODAY BY in every theme pack, and the reel, recorded by the simulator as the display draws it. It takes about 45 minutes, a build for each pack and scheme, and needs ImageMagick and ffmpeg.

- It builds this checkout's image and runs it in a throwaway stack of its own (a database whose data is inside its container, an internal network, every name `luxtokens-screens-<pid>`), copies dev's last DAYS days into it read-only (over ssh to the dev host, as `make dev-sync` reads prod) and moves them forward to end now, so Today is live. Its servers are made up: `scripts/screens/influx.py` stands in for InfluxDB. The pinned Playwright image (`SCREENS_BROWSER`) takes the shots. Everything it started is removed when it exits.
- The screenshots (what the window shows, and `-full` for the whole page) and `report.json` land in `.screens/` (`SCREENS_OUT`), which git ignores.

## Admin commands

[Admin](ADMIN.md) writes its commands for a server run from the public images. From a checkout:

- **dev**: `make dev-shell` opens a shell in the dev app container; or run one command with `DOCKER_HOST=ssh://devhost docker compose --env-file .env.dev -f compose.yml --profile dev exec -T app-dev <command>`. Its log is `… logs app-dev`.
- **prod**: on the prod node (`PROD_NODE`), in `PROD_DIR`: `docker compose exec -T app <command>`.

## Display firmware on dev

A release's image carries the release's build (published with `make publish-artifact` and pinned by digest in the Dockerfile). Dev's folder starts empty and holds only what you put there. To put this commit's build on dev, from the main checkout with nothing uncommitted:

```sh
make firmware-dev
```

It builds the commit's release firmware (no server built in), copies that one build into dev's firmware folder (the `luxtokens_firmware_dev` volume), and ends with `dev offers firmware <version>`, or fails if dev offers any other build. The page shows it at once. `make firmware-dev FW=<dir holding one d1001/<version>/>` puts an existing build there instead, with the same check. When the copy or the check fails, the build is kept, and the line it ends with names the `FW=` command that tries again.

In an issue's worktree, `make firmware-dev` builds the commit's firmware and keeps it, and prints the command that puts it on dev from the main checkout (`make -C <main checkout> firmware-dev FW=<the build>`): dev is deployed only from there, where its `.env.dev` lives.

## Deploying

- Every deploy migrates first: `alembic upgrade head` runs once in a throwaway container of the new image (`DEV_MIGRATE` / `PROD_MIGRATE`), before the app restarts on it. A rollback passes `PROD_MIGRATE=`.
- Dev: land on `main`, then from the main checkout `make dev-deploy` (build, scan, push `:sha-<commit>`, pin it on the dev host, wait healthy, then `make smoke` through the dev name).
- `make smoke`'s signed-in probe reads `GET /api/v1/usage/today` as dev's own smoke-check display: a device registered on dev with no hardware behind it and claimed in dev's Admin, named "smoke check". Its key is `SMOKE_AUTH_TOKEN=ltd_…` in the main checkout's `.env.smoke` (`SMOKE_KEY_FILE`), never committed and loaded by no stack, so no container holds it; only `make smoke` reads it, the file's last such line. The server keeps only its hash: if the key is lost or the device is deleted, register a new one (`POST /api/v1/devices/register` with a locally administered MAC, `02:…`), put its `api_key` in `.env.smoke` in place of the old line and claim its code.
- `make smoke` ends with `make smoke-browser`: Chromium opens every page of the dev stack, signed out and signed in, and fails on an error status, a console error, a failed request or a serious accessibility fault. It signs in as `smoke-browser`, a user only dev has, whose password is in the main checkout's `tests/browser/.env` (`SMOKE_BROWSER_READER_USER`, `SMOKE_BROWSER_READER_PASSWORD`; git-ignored, mode 600). The pages it leaves out, each with why, and the journeys it clicks through are `tests/browser/journeys.py`. If the password is lost, reset it with the recovery command in [Admin](ADMIN.md), sign in once to choose the new one, and write that there.
- Prod: `make release` (owner's step), then `make prod-deploy`: the emitted prod-deploy block in the Makefile, whose header and settings say what it does and checks (here `PROD_URL` + `PROD_VERSION_PATH`, `<PROD_URL>/health/live`). It deploys `VERSION` unless given `VERSION=<version>`; a rollback is `make prod-deploy VERSION=<the previous version> PROD_MIGRATE=`. On the node, compose reads only `<PROD_DIR>/.env`, which every `prod-deploy` writes from the local `.env.prod`: to change a prod setting or the token, edit `.env.prod` and run `make prod-deploy VERSION=<the version prod runs> PROD_MIGRATE=`.

## Off-site backup

Production's database leaves the server every 4 hours (a dump over 500 MB is not sent hourly): compose's `backup` service (`docker/backup/Dockerfile`, `scripts/backup.sh`, luxarch's emitted script, never edited) dumps it, encrypts the dump with age, signs it and sends it to a bucket whose copies nobody can delete for 30 days. The first dump of each day is restored inside the container and must match the live tables to the row. The standard is `luxarch --doc FLEET-BACKUP-STANDARD`.

It is how we run our own production, not a feature of luxtokens: the public guides, the release notes and the public registry leave it out, and nobody else is offered it. It has a compose profile of its own, `backup`, which only our production names (`PROD_PROFILES`), and its image stays in our own registry. `make release-public` would copy it to the public one with the app, so it refuses until the image block can leave one image out.

Read by `compose.yml` for that profile alone:

| Setting                                                  | Required | Is                                                                                              |
| -------------------------------------------------------- | -------- | ----------------------------------------------------------------------------------------------- |
| `BACKUP_S3_BUCKET`                                       | yes      | the bucket, with a default object lock of 30 days                                               |
| `BACKUP_S3_ACCESS_KEY_ID`, `BACKUP_S3_SECRET_ACCESS_KEY` | yes      | a key that can add and read objects there, and not delete them                                  |
| `S3_REGION`, `S3_ENDPOINT_URL`                           | yes      | where the bucket is                                                                             |
| `BACKUP_AGE_RECIPIENT`                                   | yes      | the public half (`age1…`) of a key made with `age-keygen`; keep the private half off the server |
| `BACKUP_SIGNING_KEY`                                     | yes      | 32 or more random characters, kept in a second place too                                        |
| `BACKUP_HEARTBEAT_URL`                                   | yes      | an address sent a `POST` after each round, and at `/fail` when one failed                       |
| `BACKUP_INTERVAL`                                        | no       | seconds between copies: ours is `14400`; `3600` when unset                                      |

- **Its settings** are in `.env.prod`, under the names in `.env.example`. The bucket's five and `BACKUP_HEARTBEAT_URL`, the monitor's address for this backup, come from infra; `BACKUP_SIGNING_KEY` is `openssl rand -hex 32`; `BACKUP_AGE_RECIPIENT` is the owner's public key. None is printed, pasted in a chat or put in an issue. The owner keeps the age private key, the bucket's key pair and the signing key in their password manager: without the first no copy opens, and without the second nobody can fetch one if the server is lost.
- **Is it working:** `docker ps` shows `luxtokens_backup` healthy while copies leave on time and one was restored in the last two days, and each round posts to the monitor. `docker logs luxtokens_backup` says what each round did.
- **When a round fails or is missed:** the monitor alerts the owner by email and Home Assistant. It runs on the server these copies protect, and nothing outside that server watches it: if the whole server stops, no alert is sent, and people notice. A `POST` to the heartbeat's address with `/fail` on its end alerts the owner at once, so it is never a test.
- **What it needs:** room in the `luxtokens_backups` volume for 48 hours of dumps and one restored database.
- **Before a migration that takes minutes:** `docker compose --profile prod --profile backup stop backup`, and `… up -d backup` after it.
- **A deploy waits for it:** `make prod-deploy` ends with a failure when any service it starts is not healthy within `PROD_WAIT` (3 minutes), this one included. While it has never sent a copy, or none has left for the interval and two hours more, deploy the app alone with `make prod-deploy PROD_PROFILES=prod`, then on the node, in `PROD_DIR`, `docker compose --profile prod --profile backup up -d backup`.

The full drill, when it first runs, after any key change and every three months. An opened dump holds everything the database does, so each command that writes one keeps it to its owner. On the prod node, in `PROD_DIR`:

```sh
umask 077
docker compose --profile prod --profile backup run --rm -T --no-deps backup fetch > luxtokens.dump.age
```

The owner opens it on their own computer, where the private key is: `umask 077; age -d -i backups.key luxtokens.dump.age > luxtokens.dump`. They copy it back with `scp -p`, and on the node:

```sh
docker compose --profile prod --profile backup run --rm -T --no-deps backup drill < luxtokens.dump
```

It prints every table's restored and live row counts and ends with `drill OK`. Delete the opened dump in both places. A real restore is [Restore](deployment/upgrading.md#restore), with this dump: before it, `docker compose --profile prod --profile backup stop backup`, and after it `… up -d backup`.

## Checks

```
curl --resolve <the dev name>:443:<the dev edge's LAN address> https://<the dev name>/health/live
curl --resolve <prod's name>:443:<the prod edge's LAN address> https://<prod's name>/health/live
```

502 means the edge routes but nothing answers at the pinned address (the stack is down).
