# luxtokens documentation

See what Claude Code is doing and spending, on every machine, live. In your browser, and on your desk.

![The desk display turning through its screens, from today's spend to the red flip clock](images/display/reel.webp)

These guides are the same in the repository and in the app, under **Docs** in the gear menu. The usage in every picture is made up.

## What it tells you

- **What is this costing?** Today, this week and this month, by repo, machine, model, skill or person: [Today](user-guide/today.md) and [Breakdowns](user-guide/breakdowns.md).
- **What is running right now?** Every active session, its subagents, and how full each one's context is: [Today](user-guide/today.md#active-now).
- **When do I work?** Spend by hour of the week, and every day on a calendar: [Trends](user-guide/trends.md#when).
- **Why is it slow?** The hooks holding your agents up, the tools that keep failing, how long each model takes to answer: [Insights](user-guide/insights.md).
- **Was this month worse than last?** One page per month, against the one before: [Report](user-guide/report.md).

## In your browser

![Today: spend, what needs a look, active sessions and today's spend by repo](images/web/today.webp)

## On your desk

The same figures on a touch screen of your own: [every screen, and how to set one up](user-guide/displays.md).

![Today's spend by repo on the desk display, as a ring](images/display/breakdown.webp)

## In your colours

Fifteen themes, each dark and light, on the pages and on the display: [Appearance](user-guide/appearance.md).

![The spend ring on the display in all 15 themes](images/display/themes.webp)

## I want to get it running

- **[Quickstart](quickstart/quickstart.md)**: from nothing to your first figures.
- **[Installation](deployment/installation.md)**: what each part is, what it needs, and every step in full.
- **[Reverse proxy](deployment/reverse-proxy.md)**: HTTPS in front of it, with nginx and Caddy examples.
- **[Claude Code setup](deployment/claude-code.md)**: point each machine's Claude Code at the server.

## I use it day to day

- [Today](user-guide/today.md): live spend, active sessions and what needs a look.
- [Trends](user-guide/trends.md): spend, tokens and sessions over any range.
- [Breakdowns](user-guide/breakdowns.md): who and what the spend went to.
- [Report](user-guide/report.md): one month against the one before.
- [Insights](user-guide/insights.md): context, hooks, tools, speed and errors.
- [Appearance](user-guide/appearance.md): themes, text size and the order of sections.
- [Desk display](user-guide/displays.md): the same figures on a reTerminal D1001.
- [FAQ](user-guide/faq.md)

## I run the server

- [Admin](ADMIN.md): accounts, passwords, displays, playlists and the database page.
- [Upgrades and backup](deployment/upgrading.md): move to a new release, back up and restore.
- [Troubleshooting](guides/troubleshooting.md): what a symptom means and what to do.

## Reference

- [Settings](reference/settings.md): every environment variable and its default.
- [Figures](reference/figures.md): where each number comes from and how it is counted.
- [API](API.md): the JSON API for usage reads and desk displays.
- [Limitations](reference/limitations.md): what it does not do.
- [Licensing](reference/licensing.md): the AGPLv3 in short.

## I read or change the code

- [Architecture](architecture/overview.md): the parts and how data moves through them.
- [Database](architecture/database.md): tables, compression, rollup and retention.
- [Web design](DESIGN.md): the rules the pages are built to.
- [Deploying a checkout](HOSTING.md): the project's own build, dev and prod targets.
- [Design decisions](adrs/) for the web shell and the display.
- [Contributing](../CONTRIBUTING.md) and [Security](../SECURITY.md)
