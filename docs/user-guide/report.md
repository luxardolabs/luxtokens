# Report

One calendar month on one page, at `/report`. It opens on this month; **Previous month** and **Next month** step through the others. Each month has an address of its own, such as `/report/2026-12`.

![A month's report: its figures against the month before, and what cost most](../images/web/report.webp)

## What is on it

- **The month's figures,** each against the month before: spend, tokens, requests, sessions, cost per session, saved by caching, cache hit rate, lines added and removed, commits.
- **Top repos, models and hosts:** the five that cost most. A name opens the month on [Trends](trends.md), filtered to it.
- **Busiest days:** the five days that cost most, and a calendar. A day opens on Trends.

The current month runs to today, and is compared with the same days of the month before, so a half month is not set against a whole one. When the month before is shorter, its last day ends the comparison: March 1 to 30 is compared with all of a 28-day February. If your data does not cover all of those earlier days, the page says there is nothing to compare, and from which day the data starts.

The days beside the title turn amber when the usage database could not be read just now and some figures, the requests among them, are from an earlier read. Requests that could not be read at all show as –, and their card says so.

Links beside the figures open the same month on Trends and [Breakdowns](breakdowns.md).
