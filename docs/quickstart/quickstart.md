# Quickstart

From nothing to your own Claude Code usage on a page. Each step here is explained in full in [Installation](../deployment/installation.md).

## Before you start

You need:

- a Linux machine with Docker and Compose v2 (`docker compose version` prints `v2` or later);
- a name for the server, such as `luxtokens.example.net`, that your machines resolve;
- an HTTPS reverse proxy running in Docker on that machine. If you have none, [Reverse proxy](../deployment/reverse-proxy.md) has nginx and Caddy examples.

HTTPS is required: the sign-in cookie is never sent over plain HTTP, and Claude Code's setup script refuses an `http://` address.

## 1. Get the files

```sh
git clone https://github.com/luxardolabs/luxtokens.git
cd luxtokens
cp .env.example .env
chmod 600 .env
```

## 2. Fill in .env

Generate three secrets, one run each:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Then set these lines, and delete every line starting with `INFLUX__` and the `METRIC_HOSTS` line:

```sh
REGISTRY=ghcr.io
TAG=2026.12.30                      # the release you want
ENVIRONMENT=production
DEFAULT_TIMEZONE=Europe/London      # yours: step 4 builds the tables in it
ALLOWED_HOSTS=luxtokens.example.net
FORWARDED_ALLOW_IPS=172.30.1.2      # your proxy's address, step 3
POSTGRES_PASSWORD=<secret 1>
DATABASE__URL=postgresql+asyncpg://luxtokens:<secret 1>@db:5432/luxtokens
OTLP__TOKEN=<secret 2>
SECRET_KEY=<secret 3>
```

Write the values without the comments. Releases are listed on [GitHub](https://github.com/luxardolabs/luxtokens/releases).

## 3. Connect your proxy

```sh
docker network create --subnet 172.30.1.0/24 prod-edge
docker network connect --ip 172.30.1.2 prod-edge <your proxy's container>
```

Have the proxy send `https://luxtokens.example.net` to `http://172.30.1.35:8000`. See [Reverse proxy](../deployment/reverse-proxy.md) for the exact lines.

## 4. Start it

```sh
docker compose --profile prod up -d db
docker compose --profile prod run --rm app alembic upgrade head
docker compose --profile prod up -d
```

`docker compose --profile prod ps` shows `luxtokens_app` and `luxtokens_db` as `healthy` within a minute.

## 5. Create your account

There are no default credentials. The app writes a one-time setup token to its log:

```sh
docker compose --profile prod logs app | grep admin_bootstrap
```

Open `https://luxtokens.example.net/setup`, paste the token, and choose a username and a password of 12 or more characters.

## 6. Send it your usage

On each machine that runs Claude Code, copy `scripts/claude_telemetry.py` over and run:

```sh
sudo python3 claude_telemetry.py set --endpoint https://luxtokens.example.net/api/v1/otlp
```

It asks for `OTLP__TOKEN`, checks the server accepts it, and writes Claude Code's settings. Exit each Claude Code session on that machine and resume it with `claude --resume`.

Ask Claude Code something. Its cost shows on **Today** within about two minutes.

## Next

- [Today](../user-guide/today.md) explains what you are looking at.
- [Upgrades and backup](../deployment/upgrading.md): set up a backup before you rely on the history.
- [Desk display](../user-guide/displays.md), if you have a reTerminal D1001.
- Nothing on the page? [Troubleshooting](../guides/troubleshooting.md#today-shows-no-usage).
