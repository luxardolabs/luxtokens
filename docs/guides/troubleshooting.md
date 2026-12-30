# Troubleshooting

Start with these two. Run them where `compose.yml` is:

```sh
docker compose --profile prod ps
docker compose --profile prod logs --tail 100 app
```

Email addresses are masked in the log. It holds no tokens or passwords, except the one-time setup token before the first account exists.

## The app does not start

It checks its settings first and names the one it refuses in the log.

| The log says                        | Do                                                                                                                          |
| ----------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `ALLOWED_HOSTS is empty`            | set it to the server's name                                                                                                 |
| `OTLP__TOKEN must be at least 32 …` | generate one ([how](../deployment/installation.md#3-write-env))                                                             |
| `DATABASE__URL holds more than …`   | `POSTGRES_PASSWORD` holds an `@`: use only letters, digits, `-`, `_`, `.` and `~`, and change it in the database too, below |
| `OTLP__RATE_LIMIT … is not a rate`  | a number and a period, such as `1200/minute`                                                                                |
| a message about `SECRET_KEY`        | generate it; a typed passphrase can be refused                                                                              |
| `database not ready`                | check `luxtokens_db` is healthy                                                                                             |
| `the database refused the app`      | `POSTGRES_PASSWORD` is not the password the database was created with, below                                                |
| a table or column does not exist    | [run the migrations](../deployment/upgrading.md#upgrade), with the app stopped                                              |

**The password was changed in `.env` and the database refuses it.** `POSTGRES_PASSWORD` is only used when the database is first created. Change it in the database too:

```sh
docker exec -it luxtokens_db psql -U luxtokens -c '\password luxtokens'
```

## Compose cannot start it

- **`network prod-edge declared as external, but could not be found`**: [create it](../deployment/installation.md#2-create-the-edge-network).
- **`Address already in use`** on the network: another container has `172.30.1.35`. `docker network inspect prod-edge` names it.
- **`Pool overlaps with other one on this address space`**: another Docker network uses `172.28.57.0/24`, the app's and its database's own. `docker network ls` and `docker network inspect` find it; remove it, or give `luxtokens_front` another range in `compose.yml` and both services' addresses with it.
- **An image is denied or not found**: check `REGISTRY` and `TAG` against the [releases](https://github.com/luxardolabs/luxtokens/releases).

## I cannot open the page

See the table in [Reverse proxy](../deployment/reverse-proxy.md#check-it): `400` is the name, `502` is the network.

## I cannot sign in

- **You sign in and land back on the form.** The browser did not keep the cookie, which it does over `http://`. Use `https://`.
- **It says "Wrong login or password." and the password is right.** After too many wrong passwords the right one is refused for a while too, in the same words, so a stranger learns nothing. Wait, or sign in from a browser you have used before.
- **`/setup` is not found.** An account exists. [Reset its password](../ADMIN.md#a-forgotten-password).
- **The setup token is refused.** Recreating the container makes a new one. Take the latest from the log.

## Today shows no usage

Work from the machine to the server:

1. On the machine, run `python3 claude_telemetry.py check`. Both answers should be `200`.
1. Exit and resume Claude Code. A session started before the setup never sends.
1. Ask it something and wait two minutes.
1. On the server, look for the machine's exports: `docker compose --profile prod logs app | grep otlp`.

| Answer | Means                                                                    |
| ------ | ------------------------------------------------------------------------ |
| `401`  | wrong token                                                              |
| `413`  | the export is over the limit: the proxy's, or `OTLP__MAX_BODY_BYTES`     |
| `429`  | too many exports from one address: does the proxy set `X-Forwarded-For`? |

## Totals show, but no requests, tools or context

The machine sends metrics and not events. `OTEL_LOGS_EXPORTER=otlp` is missing. Run the setup script again.

## Everything says stale

The app cannot read its database, or the InfluxDB if one is set. The log names which.

## The container is unhealthy but the page works

Health covers InfluxDB when it is set. If you no longer run one, take the `INFLUX__` lines out of `.env` and run `docker compose --profile prod up -d`.

## Days do not match

A day runs from midnight in `DEFAULT_TIMEZONE`. If you changed that setting after creating the tables, requests and Insights' counts by day still follow the old zone's days ([more](../reference/limitations.md#time-zone)).

## A display

See [Desk display](../user-guide/displays.md#when-something-is-wrong).

## Ask for help

Open an [issue](https://github.com/luxardolabs/luxtokens/issues) with the version (foot of the gear menu), what you did, and the log lines around it. Report anything about security [privately](../../SECURITY.md).
