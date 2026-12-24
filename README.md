# luxtokens

**One small page of Claude Code usage and spend across every machine, live.**

Claude Code exports its usage over OpenTelemetry (OTLP) straight to luxtokens, which stores every data point and event in its own TimescaleDB. The pages read from that store: Today (live spend, active sessions and each agent's context), Trends, Breakdowns, a monthly Report and Insights (hooks, tools, models, errors and what needs a look). Optional desk displays (Seeed reTerminal D1001) show the same figures on your desk.

A Luxardo Labs project, released as an open-source give-back under AGPLv3.

______________________________________________________________________

## What it needs

- Docker with Compose v2.
- An HTTPS reverse proxy in front of it, on your LAN or VPN. luxtokens is meant for a private network, not the open internet, and its sign-in cookie is `Secure`, so the pages are reached over HTTPS only.
- Claude Code on each machine whose usage you want to see.
- Optional: an InfluxDB with Telegraf's `system` bucket, for the hosts' CPU and memory on Today. Without one, that section is not shown.

## Running it

The [Quickstart](docs/quickstart/quickstart.md) goes from nothing to your first figures: get the compose file, fill in `.env`, connect your HTTPS proxy, start it, create your account, and point Claude Code at it. It is the same `compose.yml` the project's own deployment runs (its `prod` profile).

[Installation](docs/deployment/installation.md) explains every step in full.

______________________________________________________________________

## Documentation

The same guides are in the app, under **Docs** in the gear menu. The [full index](docs/README.md) lists them all.

- **Start:** [Quickstart](docs/quickstart/quickstart.md), [Installation](docs/deployment/installation.md), [Reverse proxy](docs/deployment/reverse-proxy.md), [Claude Code setup](docs/deployment/claude-code.md), [FAQ](docs/user-guide/faq.md)
- **Use it:** [Today](docs/user-guide/today.md), [Trends](docs/user-guide/trends.md), [Breakdowns](docs/user-guide/breakdowns.md), [Report](docs/user-guide/report.md), [Insights](docs/user-guide/insights.md), [Appearance](docs/user-guide/appearance.md), [Desk display](docs/user-guide/displays.md)
- **Run it:** [Admin](docs/ADMIN.md), [Upgrades and backup](docs/deployment/upgrading.md), [Troubleshooting](docs/guides/troubleshooting.md)
- **Reference:** [Settings](docs/reference/settings.md), [Figures](docs/reference/figures.md), [API](docs/API.md), [Limitations](docs/reference/limitations.md), [Licensing](docs/reference/licensing.md)
- **Internals:** [Architecture](docs/architecture/overview.md), [Database](docs/architecture/database.md), [Web design](docs/DESIGN.md), [Deploying a checkout](docs/HOSTING.md), [the design decisions](docs/adrs/), [the display's firmware](firmware/d1001/)

______________________________________________________________________

## Contributing

luxtokens is an open-source give-back: there is no roadmap commitment and no expectation that you contribute. Fixes and improvements are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: [SECURITY.md](SECURITY.md).

______________________________________________________________________

## License

luxtokens is licensed under the **GNU Affero General Public License v3.0 (AGPLv3)**: see [LICENSE](LICENSE) and [NOTICE](NOTICE). If you run a modified version as a service for others, you have to make its source available to them too.

Built by [Luxardo Labs](https://www.luxardolabs.com).
