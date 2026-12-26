# Installation

How to run luxtokens from its public images. The committed `compose.yml` is the one the project's own deployment runs; you use its `prod` profile.

## What runs

| Container       | Image                           | Does                                                          |
| --------------- | ------------------------------- | ------------------------------------------------------------- |
| `luxtokens_app` | `ghcr.io/luxardolabs/luxtokens` | the web pages, the JSON API and Claude Code's intake, on 8000 |
| `luxtokens_db`  | `timescale/timescaledb`         | PostgreSQL 18 with TimescaleDB, which holds all usage         |

Neither publishes a port on the host. Your reverse proxy reaches the app over a Docker network, and only the app reaches the database.

## Requirements

- Docker with Compose v2, on amd64 or arm64.
- About 256 MB of memory for the app, and what PostgreSQL needs beside it.
- Disk for the history. It depends on how much you use Claude Code; **Admin → Database** shows the size, the daily growth and how much compression saves.
- An HTTPS reverse proxy ([examples](reverse-proxy.md)).
- A private network. luxtokens is meant for a LAN or a VPN, not the open internet.

InfluxDB is optional, and only adds the hosts' CPU and memory to Today ([below](#host-cpu-and-memory-optional)).

## 1. Get the compose file

```sh
git clone https://github.com/luxardolabs/luxtokens.git
cd luxtokens
```

Only `compose.yml`, `.env` and `scripts/claude_telemetry.py` are used to run it. The images hold everything else.

## 2. Create the edge network

The app joins a Docker network named `prod-edge` at the fixed address `172.30.1.35`. Create it once:

```sh
docker network create --subnet 172.30.1.0/24 prod-edge
```

Then connect your proxy's container to it at a fixed address, because the app trusts forwarded headers from that address only:

```sh
docker network connect --ip 172.30.1.2 prod-edge <your proxy's container>
```

If your proxy is itself run by Compose, declare the network and the address there instead, so they survive the container being recreated ([example](reverse-proxy.md#joining-the-network)).

## 3. Write .env

```sh
cp .env.example .env
chmod 600 .env
```

Set these. [Settings](../reference/settings.md) describes every key.

| Key                   | Value                                                                                |
| --------------------- | ------------------------------------------------------------------------------------ |
| `REGISTRY`            | `ghcr.io`                                                                            |
| `TAG`                 | a [release](https://github.com/luxardolabs/luxtokens/releases), such as `2026.12.30` |
| `ENVIRONMENT`         | `production`                                                                         |
| `ALLOWED_HOSTS`       | the name you open it at                                                              |
| `FORWARDED_ALLOW_IPS` | your proxy's address on `prod-edge`: `172.30.1.2`                                    |
| `POSTGRES_PASSWORD`   | a generated secret                                                                   |
| `DATABASE__URL`       | the same password inside the URL                                                     |
| `OTLP__TOKEN`         | a generated secret; every Claude Code machine sends it                               |
| `SECRET_KEY`          | a generated secret; signs the sign-in cookie                                         |

Generate each secret with:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

The output is safe inside `DATABASE__URL`. A password you type yourself may not be: a character such as `@` or `/` would have to be percent-encoded there (`%40`, `%2F`). Write one you typed in single quotes, in both settings: without them compose reads a `$` as the start of a variable and a `#` after a space as a comment.

Delete the `INFLUX__` lines and `METRIC_HOSTS` unless you have an InfluxDB. Set `DEFAULT_TIMEZONE` to your own zone now, such as `Europe/London`: the next step builds the daily summary in it, and [changing it later](../reference/limitations.md#time-zone) does not rebuild that.

## 4. Start the database and create the tables

```sh
docker compose --profile prod up -d db
docker compose --profile prod run --rm app alembic upgrade head
```

The app never changes the database's tables by itself. You run this once now, and again after each upgrade.

## 5. Start the app

```sh
docker compose --profile prod up -d
docker compose --profile prod ps
```

Both containers should read `healthy` within a minute. Check it through your proxy too:

```sh
curl https://luxtokens.example.net/health/live
```

## 6. Create the account

There is one account and no default password. While no account exists, the app writes a one-time token to its log at every start:

```sh
docker compose --profile prod logs app | grep admin_bootstrap
```

Open `/setup`, paste the token, and choose a username and a password of 12 or more characters. After that `/setup` is gone for good.

To create the account without the page, set `INITIAL_ADMIN_USERNAME` and `INITIAL_ADMIN_PASSWORD` in `.env` before the first start: a name of 2 to 64 letters, digits, `.`, `_` or `-` (not an email address), and a password of 12 or more characters, in single quotes. The first sign-in then asks for a new password. [Admin](../ADMIN.md#signing-in) has the rest: password changes, a forgotten password and signing out everywhere.

## 7. Point Claude Code at it

See [Claude Code setup](claude-code.md). Until a machine sends something, every page is empty.

## Host CPU and memory (optional)

Today can show each machine's processor and memory beside its Claude Code usage. This needs an InfluxDB v2 that Telegraf already writes its `cpu`, `mem`, `swap` and `system` measurements to. luxtokens only reads it.

1. Create a read-only token for the bucket Telegraf writes to.

1. Add to `.env`:

   ```sh
   INFLUX__URL=http://influxdb.example.net:8086
   INFLUX__ORG=example-org
   INFLUX__SYSTEM_BUCKET=system
   INFLUX__TOKEN=<the read-only token>
   METRIC_HOSTS=host-a.example.net,host-b.example.net
   ```

   `METRIC_HOSTS` lists Telegraf's `host` tags, in the order you want them shown.

1. `docker compose --profile prod up -d`

With `INFLUX__URL` set, the app counts as ready only while that InfluxDB answers.

## Removing it

`docker compose --profile prod down` stops and removes the containers and keeps your data in the `luxtokens_timescaledb` volume. Deleting that volume deletes your whole history.

On each machine, take the `OTEL_` keys and `CLAUDE_CODE_ENABLE_TELEMETRY` out of Claude Code's [managed settings](claude-code.md#where-the-settings-live).
