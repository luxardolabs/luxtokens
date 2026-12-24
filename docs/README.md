# luxtokens documentation

luxtokens shows what Claude Code uses and spends across every machine you run it on, live. These guides are the same in the repository and in the app, under **Docs** in the gear menu.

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
