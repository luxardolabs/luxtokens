# Trends

Spend, tokens and sessions over time, at `/trends`: is it going up, when do you work, and what did a given week go on?

![The Trends page over 30 days, with spend by hour of the week and by day](../images/web/trends.webp)

Everything you choose is in the page's address, so you can bookmark a view or go back to it.

## Choose what to see

- **Range:** the last 7, 30 or 90 days, this month, last month, all of it, or **custom** for your own dates. Today is included.
- **Repo:** click one or more to see only those.
- **filter:** the same for host, model, skill, MCP server, effort, source and user. Several values of one kind mean any of them; different kinds must all match.
- Each filter in use shows as a chip. Click it to remove it, or **clear all**.

A menu offers the 12 biggest spenders of each kind.

## The figures

Two lines at the top compare **this week** with the same days of last week, and **this month** with the same days of last month, or with all of it on the month's last day.

The cards under them cover your range, each against the period before: as many days just before your range. **This month** compares with the same days of last month, and **last month** with the whole month before it ([more](../reference/figures.md#days-weeks-and-months)). If your data does not cover all of that earlier period, there is nothing to compare, and the page says from which day the data starts. **Month on pace for** carries this month's spend so far to the month's end; if your data starts within the month, from that day.

## The chart

Three rows of choices:

- **What:** spend, tokens or sessions.
- **One bar per:** day, week or month.
- **Split by:** type (model family for spend, token type for tokens), model, repo, host or user. The six largest get their own colour; the rest are **other**.

A paler bar holds only a part of its day, week or month: today is in it, or your range starts or ends inside it. Daily bars also carry a 7-day average line.

## Tokens

Choosing **tokens** adds the figures that show how well caching works for you:

![Trends with tokens chosen: tokens per day, the token cards and what caching saved](../images/web/trends-tokens.webp)

- **Token cards:** each token type, the cache hit rate, what caching saved, tokens per dollar and output per session.
- **Saved by caching** and **tokens per dollar** over time.
- **Tokens by repo, model and host:** the 10 largest of each. A name filters the page to it.

"At least" beside a saving means it is a lower bound ([how](../reference/figures.md#saved-by-caching)).

## When

Spend by hour of the week, so you can see when you work. It covers at most the last 90 days of your range. It cannot show a filter on **(all others)**, the names a very full day counts together ([more](../reference/figures.md#days-weeks-and-months)), and says so.

## By day

A calendar of at least a year. Darker is more. Click a day to open it alone.
