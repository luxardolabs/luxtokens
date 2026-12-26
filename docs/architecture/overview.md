# Architecture

How luxtokens is put together, for reading or changing the code. [Contributing](../../CONTRIBUTING.md) covers running the checks.

## The parts

```
Claude Code (each machine)
      │  OTLP over HTTPS, bearer token
      ▼
 your proxy ──► app ◄──► TimescaleDB
      ▲          │
      │          └─ reads only ─► InfluxDB (optional: hosts' CPU and memory)
 browsers and desk displays
```

- **The app** is one FastAPI process. It takes Claude Code's exports, draws the pages, and serves the JSON API.
- **TimescaleDB** holds everything: usage, the account, displays and playlists.
- There is no queue, cache server or worker. Scheduled work (compression, the daily summary, deleting old events) is run by TimescaleDB itself.

## In: from Claude Code to a row

1. Claude Code posts metrics and events to `/api/v1/otlp/v1/metrics` and `/logs`.
1. The app checks the token, the rate and the size, then decodes the body (protobuf or JSON).
1. Each metric point and event becomes one row. A point the app cannot count, such as a cumulative one, is reported back and not stored.
1. A unique index on the row's identity means an export sent twice is stored once.

`app/api/v1/routers/`, `app/services/core/otlp_ingest_core_service.py`, `app/services/core/_otlp_decode.py`

## Out: from rows to a page

**Today** is read by one background loop, not by requests. While someone is looking, it reads the page every 15 seconds into one board, and each request draws from that. The figures summed from the day's events (cache, speed, tools and hooks) are read every 5 minutes instead. The alerts and the context chart are read when a page asks, one read shared by every page: the alerts at most once a minute, the chart every 15 seconds. Ten open tabs cost the database the same as one. When nobody is looking it stops.

**Trends, Breakdowns and Report** share a history: totals per day for every combination of repo, host, model and the other labels. A day is read once and kept. Filters and splits are computed from it in memory.

**Insights** reads the events themselves for context, errors, hooks, tools, speed, subagents and MCP connections, over the exact range chosen. Permissions, skills, slash commands and kinds of compaction come from the daily summary, in whole days.

`usage_core_service.py`, `history_core_service.py` and `insights_core_service.py` in `app/services/core/`

## Layers

```
router  →  view service  →  core service  →  crud  →  models
```

| Layer         | Folder                | Holds                                         |
| ------------- | --------------------- | --------------------------------------------- |
| Web routers   | `app/web/routers/`    | pages: HTTP only                              |
| API routers   | `app/api/v1/routers/` | JSON: HTTP only, straight to a core service   |
| View services | `app/services/views/` | what a template needs, charts as SVG included |
| Core services | `app/services/core/`  | the logic; knows nothing of HTTP              |
| CRUD          | `app/crud/`           | every query                                   |
| Models        | `app/models/`         | tables and fixed sets of values               |

`make arch` fails a change that crosses them.

## Front end

Server-drawn Jinja templates with htmx for refreshes and a few small scripts. No framework, and no inline script, so the Content-Security-Policy can forbid it. Tailwind compiles the styles when the image is built, and every colour is a theme variable. [Web design](../DESIGN.md) has the rules, and [ADR-001](../adrs/001-web-pages-one-shell-fleet-stack.md) the reasons.

## Security

- Every page is behind the sign-in; a new route is closed until it is listed as public.
- The intake takes only its token, and a display only its own key, which the server stores as a hash.
- A request another website starts is refused before any route runs.

The whole model is in [Security](../../SECURITY.md).

## The display

`firmware/d1001/` is ESPHome with LVGL. A display registers, is claimed in Admin, then reads the JSON API on a timer; the server never connects to it. The protocol is in [API](../API.md#device-api). How it draws is in [ADR-002](../adrs/002-d1001-screens-own-design.md), [ADR-003](../adrs/003-d1001-draw-once-animate-cheap.md) and [the display's design](../../firmware/d1001/DESIGN.md).

The firmware is built with each release and shipped inside the app's image, so a server always offers the firmware that matches it.

## Health

| Path            | Answers `200` when                                                                |
| --------------- | --------------------------------------------------------------------------------- |
| `/health/live`  | the process is up; the answer names its version                                   |
| `/health/ready` | the database answers, the last read succeeded, and InfluxDB answers if one is set |
