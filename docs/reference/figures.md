# Figures

Where each number comes from, and how it is counted.

## Where the data comes from

Claude Code sends two things:

- **Metrics,** once a minute: cost, tokens, sessions, lines and commits, each the amount since the last one. Spend, token and session totals are sums of these, kept for good.
- **Events,** as they happen: each API request, tool run, hook run, subagent, compaction, error and more. Requests, times and context come from these.

Events are kept 30 days in full. After that a daily summary remains, so counts by day go back all the way, but typical and slow times do not.

## Spend

The cost Claude Code itself reports: the usage at API prices. luxtokens does not price it again.

On a subscription, it is what the same usage would have cost through the API, not your bill. For what you owe, use Anthropic's own billing pages.

## Days, weeks and months

A day runs from midnight to midnight in `DEFAULT_TIMEZONE`. Weeks start on Monday. "The period before" is the same length just before, except that a month is compared with the month before it, and a part month with the same days of the month before (all of it on the month's last day). Which rule applies depends on the range you chose, not on the day: the last 7 days are always compared with the 7 before them. Dates you pick yourself are compared as a month when they are one, or start on its first day; a single day is always compared with the day before it.

A change in percent is left out when the earlier figure is zero or below, as what caching saved can be.

A day with more than 5,000 combinations of repo, host, model and the other labels keeps the 1,000 most telling names of each kind, or fewer, and counts the others together as **(all others)**. Its totals stay exact. The hours on Trends are not kept by those names, so they cannot show a filter that chooses **(all others)**, or a name that may be counted in it, and say so.

Requests are counted by whole day; everything else up to the moment you look. So when a machine's clock runs fast, its newest requests can show a few minutes before the spend they belong to.

## Tokens

| Type        | Is                                           |
| ----------- | -------------------------------------------- |
| input       | prompt tokens sent and not served from cache |
| output      | what the model wrote                         |
| cache read  | prompt tokens served from the cache          |
| cache write | prompt tokens stored in the cache            |

A total counts all of them, so cache reads usually dominate it.

**Cache hit rate** is cache read ÷ (input + cache read + cache write).

## Saved by caching

What the cached tokens would have cost as plain input, less what they did cost. Reading from the cache is cheaper than input; writing to it is dearer.

- **Today** prices each request at its own rate.
- **Trends** and **Report** say "at least": the metrics do not say which kind of cache write was used, so each is priced at the dearest.

It needs the model's prices, which are built into each release. A model the release does not know shows `–`.

## Context

What one request sent the model: input + cache read + cache write. The next request usually sends it all again plus what is new, so it grows until a compaction.

## Sessions

Counted when a session starts, on that day. A session that runs past midnight costs money on both days and is counted on the first.

## Typical and slow

**Typical** is the median: half were faster. **Slow** is the 90th percentile: 1 in 10 took longer. On Today's speed table the second figure is the slowest 1 in 20.

## (none) and –

- **`(none)`** is usage without that label. It is always counted.
- **`–`** is a figure that is not known, as opposed to zero.

## How fresh it is

| Page                       | Reads again                                                                                                                   |
| -------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| Today                      | every 15 seconds while someone is looking; its alerts every minute, its cache, speed, tools and hooks figures every 5 minutes |
| Trends, Breakdowns, Report | today's figures at most once a minute; the last 3 days every 15 minutes, older ones every 6 hours                             |
| Insights                   | hooks, tools, speed, subagents and MCP: every 5 minutes, for today every minute                                               |

So usage a machine sends late for an old day can take a few hours to show.
