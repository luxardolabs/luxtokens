# Claude Code setup

Claude Code can export its own usage over OpenTelemetry. This points it at your server. Do it once on each machine.

## With the script

`scripts/claude_telemetry.py` needs Python 3.9 or later and nothing else. Copy it to the machine and run:

```sh
sudo python3 claude_telemetry.py set --endpoint https://luxtokens.example.net/api/v1/otlp
```

It asks for the token (`OTLP__TOKEN` in the server's `.env`) without showing it. `--token-file FILE` reads it from a file instead.

It tests the server with the token first and changes nothing unless both answers are `200`:

| It prints                    | Means                                                                  |
| ---------------------------- | ---------------------------------------------------------------------- |
| `metrics 200` and `logs 200` | the token works; the settings are written                              |
| `401`                        | the token is wrong                                                     |
| `unreachable`                | the machine cannot reach the server, or does not trust its certificate |

Then **exit each Claude Code session on that machine and resume it** with `claude --resume`. Claude Code reads its settings only when it starts.

To see where a machine sends, and test it again, without changing anything:

```sh
python3 claude_telemetry.py check
```

## Where the settings live

The script writes Claude Code's system-wide managed settings, which outrank every user's own `~/.claude/settings.json`:

| System | File                                                            |
| ------ | --------------------------------------------------------------- |
| macOS  | `/Library/Application Support/ClaudeCode/managed-settings.json` |
| Linux  | `/etc/claude-code/managed-settings.json`                        |

Claude Code reads every `managed-settings.d/*.json` in the same folder over that file. While one of them sets an `OTEL_` key, `CLAUDE_CODE_ENABLE_TELEMETRY` or `otelHeadersHelper`, `set` changes nothing and names it: take those lines out of it, then run `set` again. `check` reads these files too, and says which one is over the managed file.

If the file exists, the script backs it up beside itself, replaces every `OTEL_` key in its `env`, sets `otelHeadersHelper` to `""`, and keeps everything else. `otelHeadersHelper` names a command whose headers replace the token, even when it is in a user's own settings; empty here, none runs. A file that is not JSON (a comment, a comma too many) is left as it is and named. A new file is readable by every user of the machine, because Claude Code runs as the user. The token in it only lets a machine send usage; it reads nothing.

## By hand

On a system the script does not support, or in a container, give Claude Code these environment variables. They can also go in the `env` object of any Claude Code settings file.

```sh
CLAUDE_CODE_ENABLE_TELEMETRY=1
OTEL_METRICS_EXPORTER=otlp
OTEL_LOGS_EXPORTER=otlp
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
OTEL_EXPORTER_OTLP_ENDPOINT=https://luxtokens.example.net/api/v1/otlp
OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer <OTLP__TOKEN>
OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta
OTEL_METRICS_INCLUDE_REPOSITORY=true
OTEL_RESOURCE_INCLUDE_HOST=1
```

| Variable                                                  | Without it                                                |
| --------------------------------------------------------- | --------------------------------------------------------- |
| `OTEL_LOGS_EXPORTER`                                      | no requests, tools, hooks, context or errors, only totals |
| `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta` | the server refuses the metrics if they are cumulative     |
| `OTEL_METRICS_INCLUDE_REPOSITORY`                         | spend has no repository and shows as `(none)`             |
| `OTEL_RESOURCE_INCLUDE_HOST`                              | usage has no host and shows as `(none)`                   |

Optional: `otelHeadersHelper`, in any settings file on the machine, names a command whose headers replace the token. To be sure none runs, set `"otelHeadersHelper": ""` at the top level of the [managed settings file](#where-the-settings-live), beside `env` and not in it.

## What is sent

Token counts, cost, sessions, lines changed, commits, and one event per API request, tool run, hook run, subagent, compaction and error. Each carries the host, repository, model and your account's email and id.

Prompt text is not sent unless you turn on Claude Code's own prompt logging. If you do, luxtokens stores it with the event for 30 days.

## Changing the token

1. Set a new `OTLP__TOKEN` in the server's `.env`.
1. `docker compose --profile prod up -d`
1. Run the script again on every machine, and restart its Claude Code sessions.

Between steps 2 and 3 a machine's exports are refused, and usage from that time can be lost.
