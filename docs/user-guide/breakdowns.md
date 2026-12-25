# Breakdowns

Who and what the spend went to, at `/breakdowns`. Ranges and filters work as on [Trends](trends.md#choose-what-to-see).

![Breakdowns by repo, each split by model](../images/web/breakdowns.webp)

## Split it

- **by:** repo, host, model, skill, MCP server, effort, source or user.
- **then:** a second one, to split each row again, such as each repo by model.

**Share of spend** shows the largest as bars. The table under it has the first 200 rows by the column it is sorted by; a last row, such as `12 more`, sums the rest. The shares and the figures at the top count every row.

## The table

| Column                                         | Shows                                   |
| ---------------------------------------------- | --------------------------------------- |
| spend                                          | cost at API prices                      |
| change                                         | spend against the period just before    |
| tokens, input, output, cache read, cache write | tokens, in total and by type            |
| sessions                                       | sessions started                        |
| requests                                       | requests to Claude                      |
| lines added, lines removed, commits            | code written                            |
| by day                                         | spend across the range, as a small line |

Click a column's heading to sort by it, where it is a link.

If your data starts partway through the period before, or after it, there is nothing to compare: the page says so, and from which day the data starts.

## Drill in

Click a name. The page filters to it and splits by the next kind. Click `my-repo` and you see that repo by model; click a model and you see that model in that repo by the next kind. Remove a chip to step back out. A name longer than 200 characters cannot be a filter, so it is not a link.

## (none)

A row named `(none)` is usage that carried no such label. Spend outside any skill has no skill, for example. Nothing is ever left out of the totals.
