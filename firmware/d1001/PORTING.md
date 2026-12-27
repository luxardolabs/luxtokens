# Porting the D1001 firmware to another app

This is for an app that runs its own reTerminal D1001 (ESP32-P4, 1280 × 800 LCD, LVGL) and wants
its screens built the way these are: luxwx first. It says which files to copy whole, which are
luxtokens' own and get replaced, and which server pieces the setup over USB needs.

Copy each file whole, at one commit, and then change it. Never rewrite one from its description.
These files run on the device as they are, and their tests and the simulator's checks prove it.

## Which commit to port from

Port from the firmware the displays run: the build the release's Dockerfile pins
(`ARG FIRMWARE_IMAGE`, by its digest). Its name is `<VERSION>+<sha>`, as Admin → Firmware on that
release's server lists it and as each display reports it. That build has run on the desk displays, and
the `<sha>` is the commit to copy from. A later commit on main may hold firmware that no display has
run yet.

## The rules that come with the files

The rules come with the code, and a new screen is held to them:

- `docs/adrs/003-d1001-draw-once-animate-cheap.md`: a page draws once; a chart is drawn into a
  picture and shown, never drawn again; no request holds the loop; the first frame of a page is
  within 250 ms on the device, and its entry animations within their frame budget.
- `docs/adrs/002-d1001-screens-own-design.md`: the D1001 has a design of its own, not the web
  page's shrunk down.
- `firmware/d1001/DESIGN.md`: the 12 px border, the grid (the top bar, the section line, the label
  column), the band below y 768 that only the page dots and the countdown use, text that does not
  fit, and how a change is validated.

## What to copy whole: the framework

None of these files is tied to luxtokens' usage figures. Copy each one and keep its test with it.
The C++ is in the `luxtokens_ui`, `luxtokens_net` and `luxtokens_portal` namespaces; rename them
throughout, in one change, if you rename them at all.

### The device and its state machine

| File | What it is |
|---|---|
| `d1001.yaml` | The device: rails, PSRAM, display, touch, speaker, update, rollback, LVGL. Replace the substitutions (the server, the device name) and the `packages:` of luxtokens pages. |
| `d1001-dev.yaml`, `common/lan_access.yaml` | The dev build: ESPHome's native API and LAN update. The published build has neither. |
| `common/base-d1001.yaml` | The state machine (PROVISION, WIFI_SETUP, CLAIMING, OPERATIONAL, IDLE, LOW BATTERY), register, config, telemetry, update, the error log, the backlight, the reset gestures and Improv. Its fetch scripts' routes are luxtokens'; the states are not. |
| `common/ota_includes.h`, `partitions-d1001.csv` | The includes the update path needs, and the partition table with `lxcfg` and `lxkeys` (below). |
| `components/luxwx_nvs/`, `components/luxwx_captive_portal/`, `components/captive_portal/` | The settings store and the setup access point. These came from luxwx and have changed since: take this copy. `portal_input.h` also holds the USB setup's address block reader and the kept keys for each server. |

### The page framework (`common/d1001/`)

| File | What it is |
|---|---|
| `rotation.h`, `read_ahead.h`, `rotation_start.yaml`, `rotation_show.yaml`, `page_settle.yaml`, `rotation_tick.yaml`, `rotation_read.yaml`, `source_fetch.yaml` | The playlist: the pages `/config` names, in order, each for its show time; swipes; the pause. `source_fetch.yaml` maps each read to its fetch script: give it your pages. |
| `chrome.h`, `refresh_chrome.yaml` | The page dots, the countdown line, the pause button, the WiFi and battery glyphs, the clock, the error pill. |
| `motion.h`, `motion_queue.h`, `entry_log.yaml` | A page's entry animations, held until the page is ready, and their frames logged. |
| `page_frames.h`, `paint_timing.h` | Each page's first frame, entry window and time painting, sent in telemetry as `page_frames`, and each paint's sections in the log. These are the numbers ADR-003 is judged by. |
| `picture.h`, `area_render.h`, `area_levels.h`, `area_chart.h`, `context_render.h`, `context_chart.h`, `donut_render.h`, `donut_chart.h`, `lv_charts.h` | Charts drawn once into a picture; the stacked area chart; the line chart of several agents over one hour; the donut of a whole's parts; LVGL's chart widget for bars and lines. |
| `table_widgets.h`, `columns.h`, `band_rows.h` | Tables made once and refilled, columns sized from what they hold, rows that stretch to fill. |
| `usage_worker.h`, `usage_client.h` | The requests to the server off the loop, over one connection held open. Rename to suit; the mechanism is the point. |
| `theme_styles.h`, `style_definitions.yaml` | The shared LVGL styles, set from the palette `/config` sends. |
| `status_line.h`, `net_failure.h`, `modal_errors.yaml` | The errors the display tells its user about, and the pop-up listing them. |
| `settings_panel.h`, `modal_settings.yaml`, `settings_open.yaml`, `settings_fill.yaml`, `settings_light.yaml`, `settings_save.yaml` | The gear's panel: brightness and theme, changed on the display and saved to the server. |
| `wake.h` | The dark screen and the touch that wakes it. |
| `ota_confirm.h`, `crash_report.h`, `config_version.h` | An update confirmed at its first good config cycle (otherwise it rolls back), the last crash in telemetry, and the settings version that tells a page its answer is stale. |
| `clock_view.h`, `flip_card.h`, `page_clock.yaml`, `paint_clock.yaml` | CLOCK and the night clock. Its foot shows luxtokens' spend: replace that line. |
| `claim_link.h`, `chrome_header.yaml`, `status_message.yaml`, `status_wifi.yaml` | The setup and status pages' shared parts. |
| `page_setup.yaml`, `page_claim.yaml`, `page_reconnecting.yaml`, `page_resetting.yaml`, `page_low_battery.yaml`, `page_firmware_update.yaml`, `page_wifi_auth_fail.yaml`, `page_wifi_not_found.yaml`, `modal_wifi.yaml` | The setup, claim and status pages. luxwx has older versions of most of them: take these. |
| `web_top.yaml`, `web_card.yaml`, `web_choice.yaml`, `web_detail.yaml`, `web_half.yaml` | The top bar, a card, a toggle button, a row's detail and a half-screen section, all drawn to DESIGN.md's grid. Each comment names the luxtokens page it follows; the widget itself is general. |

### The simulator and the checks

| File | What it is |
|---|---|
| `d1001-host.yaml`, `common/base-d1001-host.yaml`, `compose.yml` | The same pages on the build machine, with no hardware. |
| `host_bench.h`, `host_redraws.h` | What drawing costs per page, and how much of the screen redraws while a page stands still. |
| `host_fixtures.h`, `host_dev.h`, `sample/` | Hostile answers (the longest names, every list full, nothing at all), and a server's saved answers: `sample/`'s, on made-up usage, or dev's. Write your own answers into the same shape. |
| `Makefile` | `unit`, `cycle-check`, `host-snapshot-all`, `host-check-dots`, `host-frames`, `host-bench`, `host-redraws`, `dev-check`, `release-firmware` and the rest. Its routes are luxtokens'; the servers and the registry come from the repo root's `Makefile.local`, which `Makefile.local.example` lists. |
| `bench/device.json`, `tooling/bench_device.py` | The bench calibrated to the device, and its estimates. |
| `tooling/check_layout.py`, `tooling/check_secrets.py` | What a build refuses: a page laid out by hand, and a secret left as its placeholder or too short. |
| `tooling/dev_display.py`, `tooling/dev_check.cpp` | The dev check: the answers fetched as a test display, and each read by the device's parsers. Its routes are luxtokens'. |
| `tooling/sample_answers.py` | Finishes a server's saved answers into `sample/`: its instants in the simulator's zone, and made-up machines' CPU and memory. |
| `tooling/palette.py` | The simulator's palette, made from the web themes. |
| `tooling/post_build_esp32_patched.py.script` | ESPHome's factory image step, patched; `compose.yml` mounts it over ESPHome's own. |
| `tests/` | The unit tests for every file above. Copy each test with its file. |
| `tests/ota_update/`, `tests/portal/`, `tests/config_answer/`, `tests/usage_net/`, `tests/screen_rules/`, `tests/night_clock/`, `tests/page_motion/`, `tests/state_machine/` | The YAML's own scripts and the network code, cut from their files (`tests/yaml_lambda.py`) and run over stand-ins for the hardware: updates and rollback, the setup portal, a bad `/config` answer, the requests, what the pages show, a night with the clock and a tap on it, and the state machine on a virtual clock. |
| `common/fonts.yaml`, `fonts/` | Inter, JetBrains Mono and Material Design Icons, at the sizes the grid uses. |

## What is luxtokens' own: replace it

These draw Claude Code usage. Use them as worked examples of a page, then write your own:

- **The answers:** `answers.h` parses luxtokens' `/api/v1/usage/*` answers. Write one parser per
  route of your API in the same form, with its tests on your real answers and on hostile ones.
- **TODAY BY's steps:** `breakdown_go.yaml` shows its next split as a page coming up is shown. A page
  with parts it turns through does the same.
- **The fetches:** `fetch_*.yaml`, one per route. Keep the form: the request goes through the
  worker, the parser fills the page's state, then the paint runs, and a failed read keeps the last
  figures and marks them stale.
- **The pages:** `page_header`, `page_sessions`, `page_requests`, `page_today_a`, `page_today_b`,
  `page_breakdown`, `page_insights`, `page_hosts`, `page_trends`, `page_when`, `page_days`, `page_spark`,
  `page_now`, `page_month`, with their `paint_*.yaml`, their `*_view.h`, `spark_chart.h`,
  `big_cards.h`, `usage_format.h`, and the rows `web_host_row`, `web_now_row`, `web_pulse_row`,
  `web_filters`.

A new page is three files and a slot. The page (`page_<name>.yaml`) builds its widgets once. Its
paint (`paint_<name>.yaml`) fills them from the page's state. Its view (`<name>_view.h`) holds the
plain C++, which `tests/` checks with no LVGL. Then give the page an `active_screen` number, a
rotation slot in `rotation.h` and its fetch in `source_fetch.yaml` (and in `read_ahead.h` `page_sources` when it shows more than one read). A page is done when
`make unit`, `make host-snapshot-all host-check-dots` (in the default theme and in light), the
hostile fixtures and `make dev-check` pass, and its `page_frames` from a display meet ADR-003.

## Setting up WiFi and the server over USB

A display is installed from the server's own Admin page, over a USB cable, from Chrome or Edge.
Nothing is typed on the display. This has a firmware half and a server half, and both are needed.

**Firmware:**

- `improv_serial:` in `common/base-d1001.yaml`. After the flash, the browser sends the WiFi network
  over the same cable. Keep `improv_serial` and `wifi` logging at INFO:
  below it, the first logs the WiFi password and the second the setup PIN.
- The `lxcfg` partition (4 KB, `partitions-d1001.csv`). The install page writes the server's
  address into it, and a display with no server yet takes it at boot (`base-d1001.yaml`, read by
  `portal_input.h` `lxcfg_server`). It takes only an https address.
- The `lxkeys` partition (24 KB). This holds each server's id, key and claim (`portal_input.h`
  `remember`, `recall`), past the factory image's end, so a display moved between servers is not
  claimed again. On a change of server the old identity is cleared first, then the address is
  written, then the new server's identity comes back, so a power cut never leaves one server's
  address with another's key.

**Server** (in this repo's `app/`, for the server app's agent to port):

- `app/services/core/install_core_service.py`: the ESP Web Tools manifest, the `lxcfg` block for
  the address the page was opened at, and the firmware name that marks a display already running
  this firmware (`OWN_FIRMWARE_NAMES`).
- `app/web/routers/admin_router.py` (`/admin/install` and its manifest and factory image routes),
  `app/services/views/admin_view_service.py` (`install_context`, `install_manifest`),
  `app/schemas/install_schema.py`.
- `app/templates/web/pages/admin/install.html`: the Install card (with Change Wi-Fi at its foot), the Firmware card and the Logs card.
- `app/static/js/install-no-erase.js`: a display already running this firmware is written without
  erasing the whole chip, so its `lxkeys` survive. `app/static/js/usb-logs.js`: a display's log
  over the cable, without restarting it.
- `app/static/js/vendor/esp-web-tools/`: ESP Web Tools, served from the app itself.
- `tests/test_install_page.py`.
- `docs/ADMIN.md`, "Installing a display over USB": what the page does, as its user sees it.

## Not for e-paper

luxwx's E1001, E1002 and LilyGo T5 draw with no LVGL: each screen is painted once per wake and the
device sleeps. The page framework, the motion and the frame budgets do not apply to them.
DESIGN.md's layout rules, the hostile answers and the snapshot checks still do. The USB setup's
firmware half is ESPHome's `improv_serial`, which an ESP32-S3 also runs over its USB port. Check it
on the hardware before relying on it.
