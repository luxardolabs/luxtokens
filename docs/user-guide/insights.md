# Insights

How your agents work rather than what they cost, at `/insights`: context, hooks, tools, speed and errors. Look here when Claude Code feels slow or something keeps failing.

![Insights over 24 hours: what needs a look, context, hooks, tools and speed](../images/web/insights.webp)

Choose today, the last 24 hours, 7 days or 30 days.

## Reading the times

Averages hide slow runs, so times come in pairs:

- **typical:** half the runs were faster.
- **slow:** 1 run in 10 took longer than this.

A figure in red is past a [limit](../reference/settings.md#alert-limits).

## Needs a look

The same alerts as on [Today](today.md#needs-a-look), over the range you chose. A hook alert also names the repos its time was spent in.

## Context

How full each agent's context was over time. A drop is a compaction. Over a day, subagents are drawn too; over a week or a month, only main agents. It draws at most 100 agents, main agents first, and at most the latest 500 compactions; past either, the heading says how many there are. A compaction that did not say what it left is drawn where it started.

**Compactions** lists the latest 25: when, where, whether you or Claude Code started it, and how many tokens it freed.

## Where time goes

| Section   | Shows                                                                          |
| --------- | ------------------------------------------------------------------------------ |
| hooks     | how often each ran, its total, typical and slow time, and how often it blocked |
| tools     | runs, failures, total, typical and slow time                                   |
| speed     | per model, how long until it starts answering and until it finishes            |
| subagents | runs, average tokens where reported, typical and slow time per agent type      |

Each table shows the 12 with the most, and any hook or tool an alert names. They count exactly the range you chose, and are read again every 5 minutes, or every minute for today.

An event waits for its hooks before the agent goes on, so a slow hook on a frequent event holds up everything.

## What happened

- **permissions:** each decision and where it came from.
- **compactions by kind:** automatic or by hand, and failures.
- **MCP connections:** attempts and failures per kind of connection.
- **errors:** what Claude said, how often, and when last. The 12 most frequent, and the last one an alert counts.
- **skills** and **slash commands:** how often each was used.

Permissions, compactions by kind, skills and slash commands are counted "by day": they cover whole days, so they can start a little before the range you chose. The section's heading names the first day.

As on Today, the arrows move a section and **Reset order** puts them back.
