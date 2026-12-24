# Limitations

What luxtokens does not do, so you can decide whether it fits.

## Scope

- **Claude Code only.** It does not see claude.ai or your own API calls.
- **Not a bill.** Spend is usage at API prices ([Figures](figures.md#spend)).
- **No budgets and no notifications.** It shows what is past a limit; it does not email you or stop anything.
- **No history from before you installed it.**

## Time zone

Set `DEFAULT_TIMEZONE` before you create the tables. The daily summary of events is built in that zone and keeps it. If you change the setting later:

- spend, tokens, sessions and every time shown follow the new zone;
- request counts on Breakdowns and Report, and Insights' tables, stay on the old zone's days, so a request can count on the day beside the one its cost is on. The further apart the zones, the more of the day that is, and west of the old zone it is most of it;
- today's requests, and the alerts on Today that come from them, are missing until midnight passes in the old zone. If you are west of it, that is most of the day;
- the app logs a warning at each start, naming both zones.

Set it back to end the difference.

## One server

- One app container and one database. There is no clustering or failover. While it is down, Claude Code carries on, but usage from a long outage can be lost.
- Run a single app container. Rate limits and the pages' held figures live in its memory.

## One account

There is one sign-in, and it sees everything. There are no roles, no read-only users, no single sign-on and no two-factor sign-in.

## Network

- HTTPS through your own proxy is required.
- It is meant for a trusted network, not the open internet.

## Data

- Events older than 30 days remain only as daily summaries.
- There is no export page. The data is in PostgreSQL ([Database](../architecture/database.md)), and the [API](../API.md) serves the desk displays.
- A label is kept to 512 bytes. An export of over 50,000 entries is refused.
- Cache savings need built-in prices, so a new model shows `–` until a release knows it.

## Displays

- Only the Seeed reTerminal D1001 is supported.
- Installing one needs Chrome or Edge on a computer.
- Emoji, and scripts beyond Latin letters, show as boxes.

## Setup script

It covers macOS and Linux. Elsewhere, set the [variables by hand](../deployment/claude-code.md#by-hand).
