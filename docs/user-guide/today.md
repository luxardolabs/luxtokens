# Today

The first page, at `/`: what Claude Code is doing and spending right now, on every machine. It refreshes itself every 30 seconds.

![The Today page, from the spend at the top to the last requests](../images/web/today.webp)

A day starts at midnight in the server's time zone. "Active" means a session that did something in the last 5 minutes.

## The top

- **today, week, month:** spend so far. A week starts on Monday, a month on the 1st.
- **tokens today:** every token of every type.
- **live** and a time: when the figures were read. It turns to **stale** when the server could not read new ones, or when your browser gets no answer from the server; the last good figures stay up.
- **The chart:** spend over the last 6 hours, coloured by model, with the rate per hour now.

Spend is what the usage costs at API prices. On a subscription it is not what you are billed ([why](../reference/figures.md#spend)).

## Needs a look

This section appears when something today is past a limit, or when that could not be checked. It then says **unavailable right now**, or **as of** the time of the last check that worked:

| Alert                       | When                                                                                   |
| --------------------------- | -------------------------------------------------------------------------------------- |
| Hooks hold your agents      | a hook's slowest tenth of runs take over 3 s (100 runs or more), or one took over 30 s |
| A tool fails often          | over 5% of its runs failed (20 runs or more)                                           |
| MCP servers fail to connect | over 5% of connection attempts failed                                                  |
| Rate limited                | 20 times or more in the day                                                            |
| Errors from Claude          | 5 or more in the day                                                                   |

Each says what happened, when last, and what to do, and links to its section in [Insights](insights.md). The limits are [settings](../reference/settings.md#alert-limits).

**Snooze** hides an alert in this browser until its problem happens again, such as one more failure, a slow hook getting slower, or a hook that is slow again on a later day. A line under the list brings snoozed alerts back.

## Servers

Processor and memory of the servers you [pinned](servers.md#pin-a-server), over 1 to 24 hours, sorted by name or by load. The link at the top right opens [Servers](servers.md), which lists every one.

With five or more pinned they stand two to a row, each chart with its percentage alone. Point at a chart for the sizes behind it. A phone keeps one to a row.

A server goes by the first part of its name (`pi` for `pi.lan`), or by all of it when two share that part. One that has sent nothing for 15 minutes says **off**, and its chart is blank for the time it was off. A figure that stopped arriving while the rest go on shows as –. This section needs an InfluxDB ([setup](../deployment/installation.md#host-cpu-and-memory-optional)) and is left out without one.

## Main vs subagent

How today's spend splits between main agents, subagents and anything else Claude Code labels.

## Active now

One row per active session, with its subagents under it, shown where it last sent from. The chart draws each agent's context over the last hour: a line that drops was compacted.

| Column  | Shows                                                                                     |
| ------- | ----------------------------------------------------------------------------------------- |
| seen    | how long ago it last did something                                                        |
| context | how much the last request sent to the model, in tokens; red from 850k, 85% of a 1M window |
| hooks   | how long the session's hooks have run today; – for the first minutes of a new session     |
| cost    | what the session has cost so far (its last 30 days)                                       |

## Today by

Today's spend split by repo, host, model, skill, MCP server, effort or user. `(none)` is spend that carried no such label.

## Today in detail

One table at a time:

- **cache:** per model, how much of the prompt came from the cache, and what that saved.
- **speed:** how long a model takes to start answering and to finish, for a typical request and for the slowest 1 in 20.
- **tools:** runs, rejections, failures and run times, the most time first.
- **code:** lines added, lines removed and commits per repo.

## Last requests

The latest requests to Claude, newest first, from the last hour.

## Arrange it

The arrows on a section move it up or down. The order is kept in this browser. **Reset order** in the gear menu puts it back. More in [Appearance](appearance.md).
