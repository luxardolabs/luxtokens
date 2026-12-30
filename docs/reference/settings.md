# Settings

Everything is set in `.env` beside `compose.yml`. Change a line, then run `docker compose --profile prod up -d`. There is nothing to configure in the pages apart from displays and each browser's [appearance](../user-guide/appearance.md).

A setting with two underscores is one inside a group: `OTLP__TOKEN` is the `token` of the intake.

Write a value you typed yourself, a password above all, in single quotes: `INITIAL_ADMIN_PASSWORD='pa$$word #1'`. Without them compose reads a `$` as the start of a variable and a `#` after a space as a comment, and the app gets another value. A generated secret needs no quotes.

## Compose

These are read by `compose.yml` itself.

| Setting             | Required | Is                                                      |
| ------------------- | -------- | ------------------------------------------------------- |
| `REGISTRY`          | no       | where luxtokens' image comes from; `ghcr.io` when unset |
| `TAG`               | yes      | the luxtokens release to run                            |
| `POSTGRES_PASSWORD` | yes      | the database's password, used when it is first created  |

## Server

| Setting               | Default           | Is                                                                                                                                                                |
| --------------------- | ----------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ALLOWED_HOSTS`       | required          | the names the app answers to, comma-separated                                                                                                                     |
| `SECRET_KEY`          | required          | signs the sign-in cookie: 32 or more generated characters. Changing it signs everyone out                                                                         |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1`       | the proxy's address; `X-Forwarded-` headers from anywhere else are ignored. `compose.yml` sets it to `172.30.1.2` in the `prod` profile                           |
| `ENVIRONMENT`         | `production`      | any other value also shows a developer page of the interface's components                                                                                         |
| `DEFAULT_TIMEZONE`    | `America/Chicago` | the time zone of days, weeks, months and every time shown, as a city: `Europe/London`, not `CET`. [Set it before you create the tables](limitations.md#time-zone) |
| `FIRMWARE_DIR`        | `/app/firmware`   | where the display firmware is; the image holds the release's                                                                                                      |

## First account

Read only while no account exists. Leave them empty to use `/setup`.

| Setting                  | Is                                                  |
| ------------------------ | --------------------------------------------------- |
| `INITIAL_ADMIN_USERNAME` | the account's name                                  |
| `INITIAL_ADMIN_PASSWORD` | its first password, which the first sign-in changes |

The name is 2 to 64 letters, digits, `.`, `_` or `-`, starting with a letter or a digit: not an email address. The password is 12 or more characters. With a name or a password it refuses, the app says why in its log and opens `/setup` instead.

## Off-site backup

Read by `compose.yml` for the `backup` profile alone. Leave them out if you do not run it.

| Setting                                                  | Required | Is                                                                                              |
| -------------------------------------------------------- | -------- | ----------------------------------------------------------------------------------------------- |
| `BACKUP_S3_BUCKET`                                       | yes      | the bucket, with a default object lock of 30 days                                               |
| `BACKUP_S3_ACCESS_KEY_ID`, `BACKUP_S3_SECRET_ACCESS_KEY` | yes      | a key that can add and read objects there, and not delete them                                  |
| `S3_REGION`, `S3_ENDPOINT_URL`                           | yes      | where the bucket is                                                                             |
| `BACKUP_AGE_RECIPIENT`                                   | yes      | the public half (`age1…`) of a key made with `age-keygen`; keep the private half off the server |
| `BACKUP_SIGNING_KEY`                                     | yes      | 32 or more random characters, kept in a second place too                                        |
| `BACKUP_HEARTBEAT_URL`                                   | yes      | an address sent a `POST` after each round, and at `/fail` when one failed                       |
| `BACKUP_INTERVAL`                                        | no       | seconds between copies; `3600` when unset                                                       |

## Database

| Setting                      | Default     | Is                                              |
| ---------------------------- | ----------- | ----------------------------------------------- |
| `DATABASE__URL`              | required    | set by `compose.yml` from `POSTGRES_PASSWORD`   |
| `DATABASE__POOL_SIZE`        | `5`         | connections kept open                           |
| `DATABASE__MAX_OVERFLOW`     | `5`         | more connections allowed when busy              |
| `DATABASE__POOL_TIMEOUT`     | `30`        | seconds to wait for a free connection           |
| `DATABASE__POOL_RECYCLE`     | `300`       | seconds before a connection is replaced         |
| `DATABASE__COMMAND_TIMEOUT`  | `60`        | seconds one statement may take                  |
| `DATABASE__APPLICATION_NAME` | `luxtokens` | the name PostgreSQL lists the connections under |

## Claude Code intake

| Setting                | Default       | Is                                                                                               |
| ---------------------- | ------------- | ------------------------------------------------------------------------------------------------ |
| `OTLP__TOKEN`          | required      | the token every machine sends: 32 or more characters, no spaces, commas, semicolons or `%` signs |
| `OTLP__MAX_BODY_BYTES` | `4194304`     | the largest export accepted, before and after decompression                                      |
| `OTLP__RATE_LIMIT`     | `1200/minute` | exports accepted per client address                                                              |

Claude Code reads the setting that carries the token (`OTEL_EXPORTER_OTLP_HEADERS`) as a comma-separated, percent-decoded list, so a token holding `,`, `;` or `%` would arrive as another one. The app does not start with such a token.

`OTLP__RATE_LIMIT` is a number and a period (`second`, `minute`, `hour` or `day`), such as `1200/minute`. The app does not start with one it cannot read.

## Alert limits

Where [Today](../user-guide/today.md#needs-a-look) and [Insights](../user-guide/insights.md) turn a figure red.

| Setting                            | Default | A figure is red when                                             |
| ---------------------------------- | ------- | ---------------------------------------------------------------- |
| `THRESHOLDS__HOOK_P90_S`           | `3.0`   | a hook's slowest tenth of runs take longer than this, in seconds |
| `THRESHOLDS__HOOK_MIN_RUNS`        | `100`   | (that limit applies from this many runs)                         |
| `THRESHOLDS__HOOK_RUN_S`           | `30.0`  | any one hook run takes longer than this, in seconds              |
| `THRESHOLDS__TOOL_FAILURE_PERCENT` | `5.0`   | a tool fails more than this share of its runs                    |
| `THRESHOLDS__TOOL_MIN_RUNS`        | `20`    | (that limit applies from this many runs)                         |
| `THRESHOLDS__MCP_FAILURE_PERCENT`  | `5.0`   | more than this share of MCP connections fail                     |
| `THRESHOLDS__RATE_LIMITS_PER_DAY`  | `20`    | at least this many rate-limited requests a day                   |
| `THRESHOLDS__ERRORS_PER_DAY`       | `5`     | at least this many other errors from Claude a day                |

## Host CPU and memory

All optional together: leave every one out and Today has no hosts section.

| Setting                 | Default               | Is                                                       |
| ----------------------- | --------------------- | -------------------------------------------------------- |
| `INFLUX__URL`           | required with a token | the InfluxDB v2 server                                   |
| `INFLUX__ORG`           | required with a token | its organisation                                         |
| `INFLUX__TOKEN`         | required with a URL   | a **read-only** token                                    |
| `INFLUX__SYSTEM_BUCKET` | `system`              | the bucket Telegraf writes to                            |
| `INFLUX__TIMEOUT_MS`    | `10000`               | milliseconds to wait for an answer                       |
| `METRIC_HOSTS`          | none                  | Telegraf `host` names to show, comma-separated, in order |

## Logging

| Setting             | Default | Is                                                                  |
| ------------------- | ------- | ------------------------------------------------------------------- |
| `LOG_LEVEL`         | `INFO`  | `DEBUG`, `INFO`, `WARNING` or `ERROR`                               |
| `LOG_FORMAT`        | `json`  | `text` for lines easier to read by eye                              |
| `LOG_MODULE_LEVELS` | none    | levels for single modules, as JSON: `{"sqlalchemy.engine": "INFO"}` |

The line with the one-time setup token is written at every `LOG_LEVEL`.

## Set by the image

`APP_NAME`, `BUILD_VERSION`, `BUILD_COMMIT` and `BUILD_TIMESTAMP` describe the build. Leave them alone.
