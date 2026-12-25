# luxtokens

**Claude Code does the work. luxtokens shows you the work.**

What every agent is doing, what it costs, and what is slowing it down. Every machine, live, in your browser and on your desk.

<p align="center">
  <a href="docs/quickstart/quickstart.md"><strong>Get started</strong></a> &nbsp;·&nbsp;
  <a href="#so-we-built-the-page-we-wanted">See what it answers</a> &nbsp;·&nbsp;
  <a href="docs/user-guide/displays.md">See the desk display</a>
</p>

<p align="center">
  <a href="docs/quickstart/quickstart.md"><img src="docs/images/display/reel.webp" width="800" alt="The desk display turning through its screens: today's spend as a ring, the last 6 hours, spend by hour of the week, live sessions, and the red flip clock"></a>
</p>
<p align="center"><em>The optional desk display, recorded from its simulator. The usage in every picture here is made up.</em></p>

## Great agents, no window

Claude Code is the best colleague we have ever had. So we gave it more to do: another project, another machine, a few subagents, all at once.

Then we lost sight of it. One session was waiting on a slow hook. Another was about to run out of context. A third had quietly cost more than the rest of the week. Each was in its own terminal, and the only way to know was to go and look.

The agents were working. We were the ones in the dark.

## So we built the page we wanted

It answers the questions you ask all day.

<table>
  <tr>
    <td width="50%"><img src="docs/images/display/sessions.webp" alt="Active sessions, with each agent's context"></td>
    <td><h3>"What is everything doing right now?"</h3>Every live session and its subagents in one place, with what each has cost and how full its context is. Step in before it compacts, not after.</td>
  </tr>
  <tr>
    <td><h3>"Why is this taking so long?"</h3>A slow hook holds up every agent, every time. luxtokens finds it, adds up the time it cost you, and tells you what to do about it.</td>
    <td width="50%"><img src="docs/images/display/insights.webp" alt="Insights: a slow hook and a failing tool, in red"></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/display/breakdown.webp" alt="Today's spend by repo, as a ring"></td>
    <td><h3>"Where did the money go?"</h3>Today, this week or this month, by project, machine, model, skill or person. Spot the project that doubled on Tuesday, on Tuesday.</td>
  </tr>
  <tr>
    <td><h3>"When do I actually work?"</h3>Every hour of your week, by what it cost. You may find out something about your Saturdays.</td>
    <td width="50%"><img src="docs/images/display/when.webp" alt="Spend by hour of the week, as a heatmap"></td>
  </tr>
</table>

<p align="center"><a href="docs/quickstart/quickstart.md"><strong>See your own: get started</strong></a></p>

## Open it anywhere

<p align="center">
  <img src="docs/images/web/today.webp" width="37%" alt="The Today page: spend, what needs a look, active sessions with their context, and today's spend by repo">
  <img src="docs/images/web/trends.webp" width="37%" alt="The Trends page: 30 days of spend by model, and spend by hour of the week">
  <img src="docs/images/web/today-phone.webp" width="23%" alt="Today on a phone">
</p>

Leave [Today](docs/user-guide/today.md) open while you work, or check it from your phone. Go back over any stretch of time with [Trends](docs/user-guide/trends.md) and [Breakdowns](docs/user-guide/breakdowns.md). Close the month with a one-page [Report](docs/user-guide/report.md).

## Or just look up

The best dashboard is the one you never have to open. A touch screen on your desk turns through your figures all day, and at night becomes a dim red flip clock.

<p align="center">
  <img src="docs/images/display/spark.webp" width="49%" alt="Spend over the last 6 hours, in large figures">
  <img src="docs/images/display/clock-red.webp" width="49%" alt="The flip clock in dim red, for the night">
</p>

It is a Seeed reTerminal D1001. Flash it from your browser, scan a code, and it is yours. [Every screen, what to buy, and how to set one up](docs/user-guide/displays.md).

## Make it yours

Fifteen themes, each dark and light, on the pages and on the display.

<p align="center">
  <img src="docs/images/display/themes.webp" width="800" alt="The spend ring on the display in all 15 themes">
</p>

## What we believe

- **Your data stays yours.** It lives in a database on your own server, and luxtokens passes it on to nobody. Your prompts are not in it unless you turn on Claude Code's own prompt logging.
- **A number should tell you what to do.** An alert says what happened, when, and how to fix it. When nothing is wrong, it says nothing.
- **It should be good to look at.** You will see it a hundred times a day. Every theme is checked for readable text and for the common kinds of colour blindness.

## Built by Luxardo Labs

We build tools we use ourselves. luxtokens began as a page to watch our own agents, and it is still on our desk. If the details matter to you, they should matter to us. It is free and open source.

## See what your agents are up to

1. **Start it** on a Linux machine with Docker, behind your HTTPS reverse proxy.
1. **Point Claude Code at it:** one script on each machine.
1. **Ask Claude something.** Its cost shows up on Today within about two minutes.

<p align="center"><a href="docs/quickstart/quickstart.md"><strong>Get started with the Quickstart</strong></a></p>

You need Docker with Compose v2 and an HTTPS reverse proxy on your LAN or VPN: luxtokens is meant for a private network, not the open internet. Costs are shown at API prices, so on a subscription they are [not what you are billed](docs/reference/figures.md#spend). An InfluxDB with Telegraf's `system` bucket is optional, and adds each machine's CPU and memory. [Installation](docs/deployment/installation.md) explains each step in full.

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

[Luxardo Labs](https://www.luxardolabs.com)
