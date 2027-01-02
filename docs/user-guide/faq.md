# FAQ

## What is luxtokens?

A small self-hosted page that shows what Claude Code uses and spends, across every machine you run it on. Claude Code sends its own telemetry to your server; nothing goes to anyone else.

## Is this what I will be billed?

Only if you pay for the API. The figures price your usage at API rates. On a Claude subscription they show what the same usage would have cost, which is useful for comparing repos, models and days.

## Does it see my prompts or code?

No. It receives counts, costs, times and names: repositories, hosts, models, tools, and your account's email. Prompt text is only sent if you turn on Claude Code's own prompt logging. [What is sent](../deployment/claude-code.md#what-is-sent) has the list.

## Does it slow Claude Code down?

Claude Code sends in the background. If the server is down, Claude Code keeps working, though usage from a long outage can be lost.

## Can it show usage from before I installed it?

No. History starts when the first machine sends to it.

## Does it work with claude.ai or the API directly?

No, only Claude Code.

## How many machines can send to it?

As many as you like, with the same token. Each shows under its own host name.

## Can several people use it?

Several people's Claude Code can send to it, and **user** is a filter everywhere. There is only one sign-in for the pages, so everyone who signs in sees everything.

## Do I need InfluxDB?

No. It only adds your servers' processor and memory: the Servers page, and a section on Today.

## Do I need the desk display?

No.

## Can I run it without HTTPS?

No. Signing in needs a secure cookie, and the script and the displays accept only `https://`. See [Reverse proxy](../deployment/reverse-proxy.md).

## Can I put it on the internet?

It is not built for that. Keep it on your LAN or a VPN.

## Why is so much of my spend "(none)"?

That usage carried no such label. For repositories, check that `OTEL_METRICS_INCLUDE_REPOSITORY` is set; the [setup script](../deployment/claude-code.md) sets it. Usage from outside a Git repository has none.

## I forgot my password

Run one command on the server: [A forgotten password](../ADMIN.md#a-forgotten-password).

## What is the license?

AGPLv3. See [Licensing](../reference/licensing.md).
