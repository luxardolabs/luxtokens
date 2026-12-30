# Upgrades and backup

## Upgrade

Read the [release's notes](https://github.com/luxardolabs/luxtokens/releases) first; one that needs an extra step says so. Then:

1. Back up the database ([below](#back-up)).

1. Get the release's files, and set `TAG` in `.env` to its version:

   ```sh
   git fetch --tags
   git checkout v<version>
   ```

1. Pull, stop the app, change the tables, start it again. The app has to be stopped: `run` starts a container at the app's own address.

   ```sh
   docker compose --profile prod pull
   docker compose --profile prod stop app
   docker compose --profile prod run --rm app alembic upgrade head
   docker compose --profile prod up -d
   ```

**From 2026.12.32 or older:** `compose.yml` now sets `DATABASE__URL`, from `POSTGRES_PASSWORD`, and `FORWARDED_ALLOW_IPS`, so the ones in your `.env` are no longer read: check that `POSTGRES_PASSWORD` is the password your `DATABASE__URL` holds. Your proxy has to be at `172.30.1.2` on `prod-edge`. A database password with any character but letters, digits, `-`, `_`, `.` and `~` has to be [changed](../guides/troubleshooting.md#the-app-does-not-start) first. Everyone signs in again once.

If `alembic upgrade head` stops with `claude_event_daily holds … day(s) … that the raw events can no longer rebuild`, no usage was changed. Your server counted requests in `America/Chicago` days while `DEFAULT_TIMEZONE` named another zone, and it is too old to count them again. With the app still stopped, keep those days as they are for this one run:

```sh
docker compose --profile prod run --rm -e DEFAULT_TIMEZONE=America/Chicago app alembic upgrade head
```

Then start the app with `docker compose --profile prod up -d`. Spend keeps your own zone, and [request counts stay in Chicago's](../reference/limitations.md#time-zone).

Claude Code sends again what the server did not accept during the restart, and a point sent twice is stored once.

The machines that send usage need nothing after an upgrade. Running the [setup script](claude-code.md#with-the-script) on them again is optional: it brings their settings up to what the release's script writes, such as turning off a command that could replace the token.

Desk displays with automatic updates on take the release's firmware by themselves within minutes. See [Admin](../ADMIN.md#firmware-page).

The version you are running is at the foot of the gear menu, with the full notes under **Releases**.

### Going back

Set `TAG` to the earlier version and run `docker compose --profile prod up -d`. If the upgrade changed the tables and the earlier version does not work with them, restore the backup you took.

### When the database's image changes

A release that brings a newer TimescaleDB says so. Once it is running, update the database to it:

```sh
docker exec luxtokens_db psql -X -U luxtokens -d luxtokens -c 'ALTER EXTENSION timescaledb UPDATE'
```

### PostgreSQL major versions

A change of PostgreSQL's major version is never only a new tag: the new server cannot read the old one's files. A release that makes one will say how. Do not point a different major version at your existing volume.

## Back up

```sh
docker exec luxtokens_db pg_dump -U luxtokens -Fc luxtokens > luxtokens-$(date +%F).dump
```

This is safe while the app runs. `pg_dump` prints warnings about circular foreign keys in TimescaleDB's own tables; they are expected.

The dump holds everything: usage, your account, displays and playlists. Keep `.env` somewhere safe too, because the dump does not hold your secrets.

Run it from cron, and copy the file off the machine:

```sh
0 3 * * * docker exec luxtokens_db pg_dump -U luxtokens -Fc luxtokens > /backups/luxtokens-$(date +\%F).dump
```

`compose.yml` also has a `backup` service, for a server with an S3 bucket whose objects are locked: it sends an encrypted copy every hour and restores one a day to prove it can. It is off unless you name its profile beside the other (`--profile prod --profile backup`), and needs every setting under [Off-site backup](../reference/settings.md#off-site-backup).

## Restore

This **replaces the whole database** with the backup. Do it on the release the backup was taken on: a backup restores only into the TimescaleDB version it came from.

```sh
docker compose --profile prod stop app
docker compose --profile prod --profile backup stop backup   # only if you run it
docker compose --profile prod up -d db

docker exec luxtokens_db psql -U luxtokens -d postgres \
  -c 'DROP DATABASE IF EXISTS luxtokens WITH (FORCE)' -c 'CREATE DATABASE luxtokens TEMPLATE template0'
docker exec luxtokens_db psql -U luxtokens -d luxtokens \
  -c 'CREATE EXTENSION IF NOT EXISTS timescaledb' -c 'SELECT timescaledb_pre_restore()'
docker exec -i luxtokens_db pg_restore -U luxtokens -d luxtokens < luxtokens-<date>.dump
docker exec luxtokens_db psql -U luxtokens -d luxtokens -c 'SELECT timescaledb_post_restore()'

docker compose --profile prod run --rm app alembic upgrade head
docker compose --profile prod up -d
docker compose --profile prod --profile backup up -d backup     # only if you run it
```

`timescaledb_pre_restore` and `timescaledb_post_restore` are required: they stop TimescaleDB's own jobs while the data loads, and start them again after.

To move to another machine, install luxtokens there up to starting the database, copy `.env` and the dump over, and restore.
