# Database

PostgreSQL 18 with TimescaleDB. The schema is built by the Alembic migrations in `alembic/versions/`, and only by them.

To look inside:

```sh
docker exec -it luxtokens_db psql -U luxtokens luxtokens
```

**Admin → Database** shows sizes, growth and whether the scheduled jobs succeed.

## Usage

### claude_metric

One row per metric point. Kept for good.

| Column                                           | Is                                                        |
| ------------------------------------------------ | --------------------------------------------------------- |
| `time`                                           | when the point's window ended                             |
| `start_time`                                     | when it began                                             |
| `name`                                           | the metric                                                |
| `value`, `unit`                                  | the amount **in that window**                             |
| `type`                                           | for tokens and lines: `input`, `cacheRead`, `added`, …    |
| `session_id`, `host_name`, `repository`, `model` | the labels read most, as columns                          |
| `attributes`                                     | every label Claude Code sent, as JSON                     |
| `series_key`                                     | identifies the series, so a repeated point is stored once |

A value is what was added in its window, never a running total. **Always sum it, never take the latest.**

| Metric                            | Counts                      |
| --------------------------------- | --------------------------- |
| `claude_code.cost.usage`          | US dollars                  |
| `claude_code.token.usage`         | tokens, by `type`           |
| `claude_code.session.count`       | sessions started            |
| `claude_code.lines_of_code.count` | lines, `added` or `removed` |
| `claude_code.commit.count`        | commits                     |

### claude_event

One row per event, with the same label columns, `body` and `attributes`. Kept 30 days. Names include `api_request`, `api_error`, `tool_result`, `tool_decision`, `hook_execution_complete`, `subagent_completed`, `compaction`, `skill_activated`, `user_prompt` and `mcp_server_connection`.

### claude_event_daily

A continuous aggregate of the events: per day, event name, host, repository, model and item (the tool, hook or skill), how many there were, how many failed, and their times summed. Kept for good. It includes events that arrived since its last refresh.

Its days are in the `DEFAULT_TIMEZONE` the tables were created with ([more](../reference/limitations.md#time-zone)).

## Scheduled jobs

TimescaleDB runs these itself:

| Job         | Does                                                                                              |
| ----------- | ------------------------------------------------------------------------------------------------- |
| compression | compresses chunks (a day of data) older than a day; the metrics' are merged into chunks of 7 days |
| retention   | drops events older than 30 days                                                                   |
| refresh     | updates the daily summary every hour                                                              |

Never refresh the daily summary over days older than 30 days. Their events are gone, and the refresh would erase what the summary holds.

## Example queries

Bound every query by `time`. Without that it reads every chunk.

Spend per repository over the last 7 days:

```sql
SELECT coalesce(repository, '(none)') AS repo, round(sum(value)::numeric, 2) AS usd
FROM claude_metric
WHERE name = 'claude_code.cost.usage' AND time >= now() - INTERVAL '7 days'
GROUP BY 1 ORDER BY 2 DESC;
```

Tokens per day and type:

```sql
SELECT time_bucket('1 day', time, 'America/Chicago') AS day, type, sum(value)::bigint AS tokens
FROM claude_metric
WHERE name = 'claude_code.token.usage' AND time >= now() - INTERVAL '30 days'
GROUP BY 1, 2 ORDER BY 1, 2;
```

The slowest hooks of the last day:

```sql
SELECT attributes->>'hook_name' AS hook, count(*) AS runs,
       max((attributes->>'total_duration_ms')::numeric) AS slowest_ms
FROM claude_event
WHERE name = 'hook_execution_complete' AND time >= now() - INTERVAL '1 day'
GROUP BY 1 ORDER BY 3 DESC NULLS LAST LIMIT 10;
```

Read as much as you like. Do not write to these tables: the pages trust them.

## Everything else

| Table                | Holds                                                      |
| -------------------- | ---------------------------------------------------------- |
| `users`              | the account: its name and the hash of its password         |
| `device`             | desk displays, their settings and a hash of each one's key |
| `device_waiting_key` | a display that registered again and waits to be claimed    |
| `device_telemetry`   | the reports displays send                                  |
| `device_playlist`    | the screens a display turns through                        |
| `alembic_version`    | the schema's revision                                      |

## Changing the schema

Add a migration; never edit one that has shipped. The app does not migrate when it starts. Changing the type of a column in `claude_metric` or `claude_event` means decompressing every chunk first.
