# luxtokens

**See what Claude Code is doing and spending, on every machine, live. In your browser, and on your desk.**

<p align="center">
  <img src="docs/images/display/reel.webp" width="800" alt="The desk display turning through its screens: today's spend as a ring, the last 6 hours, spend by hour of the week, live sessions, and the red flip clock">
</p>
<p align="center"><em>The desk display's own screens and animations, recorded from its simulator. The usage in every picture here is made up.</em></p>

## What it tells you

- **What is this costing?** Today, this week and this month, by repo, machine, model, skill or person.
- **What is running right now?** Every active session, its subagents, and how full each one's context is.
- **When do I work?** Spend by hour of the week, and every day on a calendar.
- **Why is it slow?** The hooks holding your agents up, the tools that keep failing, how long each model takes to answer.
- **Was this month worse than last?** One page per month, against the one before.

## In your browser

<p align="center">
  <img src="docs/images/web/today.webp" width="37%" alt="The Today page: spend, what needs a look, active sessions with their context, and today's spend by repo">
  <img src="docs/images/web/trends.webp" width="37%" alt="The Trends page: 30 days of spend by model, and spend by hour of the week">
  <img src="docs/images/web/today-phone.webp" width="23%" alt="Today on a phone">
</p>

There is a page for [today](docs/user-guide/today.md), [trends](docs/user-guide/trends.md), [breakdowns](docs/user-guide/breakdowns.md), a monthly [report](docs/user-guide/report.md), and [insights](docs/user-guide/insights.md) into what slows your agents down. They work on a phone too.

## On your desk

The same figures on a Seeed reTerminal D1001, a 1280 × 800 touch screen. Flash it from your browser, scan a code, and it is yours. It is optional, and you can have as many as you like.

<p align="center">
  <img src="docs/images/display/breakdown.webp" width="49%" alt="Today's spend by repo, as a ring">
  <img src="docs/images/display/when.webp" width="49%" alt="Spend by hour of the week, as a heatmap">
  <img src="docs/images/display/spark.webp" width="49%" alt="Spend over the last 6 hours, in large figures">
  <img src="docs/images/display/sessions.webp" width="49%" alt="Active sessions, with each agent's context">
  <img src="docs/images/display/trends.webp" width="49%" alt="30 days of spend, tokens, sessions, lines and commits">
  <img src="docs/images/display/clock-red.webp" width="49%" alt="The flip clock in dim red, for the night">
</p>

[Every screen, and how to set one up](docs/user-guide/displays.md).

## In your colours

Fifteen themes, each dark and light, on the pages and on the display. Every one is checked for readable text and for the common kinds of colour blindness.

<p align="center">
  <img src="docs/images/display/themes.webp" width="800" alt="The spend ring on the display in all 15 themes">
</p>

## How it works

Claude Code sends its usage straight to luxtokens over OpenTelemetry. luxtokens keeps every data point in its own database, on your own server. luxtokens passes it on to nobody, and your prompts are not in it unless you turn on Claude Code's own prompt logging.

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
