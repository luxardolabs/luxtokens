# D1001 screen design

The one set of layout rules every usage screen follows, on the 1280 × 800 panel. A new or changed
screen is checked against it in the simulator before it goes to the owner, in the default theme
and in light (`screenshots/`, `screenshots/light/`):

    make host-snapshot-all host-check-dots
    make host-snapshot-all host-check-dots HOST_SCHEME=light SHOTS=screenshots/light

`HOST_THEME` picks any of the web page's packs. The figures are a server's own answers on made-up
usage (`sample/`), read with the device's parsers; `make docs-pictures`, at the repo's root, writes
them and draws the web pages' pictures on the same usage.

The hostile answers (`common/d1001/host_fixtures.h`) show the same pages with the longest names,
figures far past a real day, every list at its cap, and nothing at all:

    make host-snapshot-all HOST_FIXTURE=huge SHOTS=screenshots/hostile/huge
    make host-snapshot-all HOST_FIXTURE=empty SHOTS=screenshots/hostile/empty

A snapshot fails when LVGL logs a warning or an error while it draws: on the device each such line holds the loop.

Another app porting these screens to its own D1001 starts from `PORTING.md`.

## Validating a change

A display change is done when these pass, in this order:

    make unit
    make host-snapshot-all host-check-dots
    make dev-check

`make unit` runs the firmware's logic, the answer parsers (`common/d1001/answers.h`) included, on the shapes docs/API.md pins and past them, and the device's own scripts over stand-ins for the hardware: the state machine on ESPHome's scheduler (`tests/state_machine`: WiFi late after a power cut, late claims, a flat battery), updates (`tests/ota_update`: a stalled network, a crash mid-download, a rollback), the setup portal (`tests/portal`), the usage task over real sockets (`tests/usage_net`: an answer that trickles, a connection reset) the lines that decide what a page shows (`tests/screen_rules`), the order of a page's paint, first frame, read and motion (`tests/page_motion`) and a night with the clock, tapped (`tests/night_clock`). `make dev-check` is the end-to-end check against dev, as the test display (`make dev-display-register`, once a machine; the owner claims it on dev): it fetches every answer a display reads with the test display's key, reads each with the device's own parser (the config's theme and packs as the gear panel reads them), saves a brightness and a scheme as the gear panel does and reads them back, checks the server refuses what the contract refuses, and puts the display's settings back (`make dev-settings`), and draws every usage page and every saved TRENDS choice from them (`-s host_data dev`) into `builds/dev-shots/`, which stays out of git because it shows dev's real hosts, repos and accounts. Dev's data is only what its own intake receives, so its days may be empty: an empty day must read as one.

A change to a page's motion is looked at, not only measured: `make host-frames SCREEN=<n>` records the page's entry as the device draws it, the screen every `FRAME_MS` (40) from its start (`host_bench.h` `record_frames`), into `.esphome/frames/` and a contact sheet, `.esphome/frames-<n>.png`. The order things fill in, and when each one finishes, are read off it. Its timings then come from the device (ADR-003).

## Text that does not fit

- Server text (names, labels) stays on one line and ends in "…" at its width (`one_line`); it
  never wraps onto the row below.
- A figure is never cut: one too wide for its column or its room shows compact ($98,765.43 as
  $98.8k, `label_fit`), and a change past 10,000% compact (▲ 100M%).
- A legend drops its last keys before it runs into a caption or past the border (`legend_fit`).
- TRENDS' seven cards (spend, tokens, sessions, lines, commits, the cache hit rate and what caching
  saved, as web Trends' figures): a card's change line says "from" the previous figure only when
  the line holds it ("nothing to compare" shortens to "–"), and under the cards each pulse row
  names its period once, in its first figure ("week $2.3k ▲ 12%", or "wk" and "mo" in both rows
  when a column needs it), the others a figure and its change.
- The text fonts draw ASCII, the accented letters of Latin-1 and Latin Extended-A, curly quotes,
  dashes and arrows (`tests/test_fonts.cpp`); other scripts and emoji draw as boxes.

## One border, everywhere

- Everything sits inside one 12 px border: text, cards, charts, bars, heatmaps and rules alike,
  from x 12 to 1268. Nothing touches the panel's edge, and nothing sits further in.
- Content ends at y 768; the band below it (y 768–800) holds the page dots and the countdown line
  and nothing else, text descenders included. `make host-snapshot-all host-check-dots` fails on a
  usage page that draws there.
- Inside the border, use all the space: a band of empty panel is a defect. Stretch the content into
  it, rather than centring it.
- Bands that are a background, not content (a page header's panel colour, a modal), still span
  the panel.

## The grid

| Band | Where | What |
|---|---|---|
| Top bar | y 4–48 (`web_top.yaml`), on every usage screen | the brand (the web's four-bar mark and LUXTOKENS), the page title and its aside on the left; the error pill, the live dot and marker, WiFi, battery, the gear and the pause button on the right |
| Section line | y 56 (a page with a row of buttons: the buttons at y 70) | the section's title (`font_web_h`, dim, uppercase) and aside (`font_web_text`, dim) on the left; its legend or buttons on the right |
| Label column | x 12 to its widest label | row labels (weekdays, host names) in `font_web_text`, as wide as the longest one shown, right-aligned so each ends 12 px from the content, centred on their row |
| Content | the label column's end + 12 to x 1268 | the plot, grid or chart that the label column labels |
| Page dots, countdown | y 768–800 (`chrome.h`, LVGL's top layer) | a dot per rotation slot, the shown one in the accent; a one-pixel line along the bottom edge that fills over the page's show time while the rotation turns |

A screen with no row labels (SPARK, MONTH, HEADER, TRENDS) has no label column, and its
content spans x 12–1268.

## Laid out by flow

As the web page's are by CSS, a usage screen's blocks are laid out by LVGL's FLEX and GRID, never
placed at coordinates written into the page:

- A usage page is its top bar (`web_top.yaml`) and one body under it, to y 768, laid out by FLEX:
  its sections follow one another down the page, each as tall as its content, and the one that
  shows the data at length (a chart, a table, a grid) takes the height the others leave
  (`flex_grow`). A row of blocks shares the width the same way (the TODAY halves, the cards).
- Within a section, text, buttons and legends are rows and columns: a title on the left and its
  aside or legend on the right are one row, spaced apart.
- A box with no layout of its own is a paint area: the page's paint script places what is inside
  it from the data (a table's rows, HOSTS' rows and legends, WHEN's and DAYS' grids, TRENDS' x
  labels), measuring the area as the page lays it out (`table_widgets.h` `laid_out_width`,
  `laid_out_height`), never the panel's coordinates.
- A stacked area chart fills the plain box the page lays out for it, at whatever size the page
  gives it (`area_chart.h` `area_paint`).

`make layout-check` (`tooling/check_layout.py`) fails naming each block a usage page places at an
x or y of its own.

## Sized from the data

A column is as wide as what it holds, never a width written into the page:

- A table's columns (`table_widgets.h` `table_fit_rows`) and TODAY BY's are each as wide as their
  widest text, head included, 20 px apart; the name or repo column takes the rest
  (`columns.h` `fit_columns`), and when the figures leave it less than 80 px the figures compact.
- A label column is as wide as its longest label (HOSTS' names, WHEN's weekdays); the charts or the
  grid take the rest (`host_view.h` `host_columns`).
- WHEN's cells are square: the grid's width sets their size, and the height they leave holds the
  spend by hour of day and the insight cards (`trends_view.h` `when_insights`).
- A chart's scale values are not row labels: as the web page's `.plot`, they sit in a gutter right
  of the bars, in JetBrains Mono, each right-aligned and level with its gridline; the gutter is as
  wide as the widest value and a gap, and the bars never run under it.
- A page with buttons is checked under each choice, not only its default: `make
  host-snapshot-trends` draws TRENDS under every range, measure, group and stack and the hostile
  answers; `make host-snapshot-choices` draws TODAY BY under each split and HOSTS under its spans
  and sorts.

## Rows fill their table

A table or bar list whose rows do not fill its space stretches them into bands that do
(`band_rows.h`): each row keeps its text line and gets a bar of its figure under it (TODAY,
ACTIVE NOW). A list long enough to fill the space stays one text line a row, the rows sharing its
height with no gap kept under them, so the last row's text ends inside the table's foot. A bar runs
the content's width; its track is the palette's track colour. TODAY BY's list fills the donut's
height in bands of its own (below).

| Table | Bar |
|---|---|
| CACHE | hit rate, in the model's colour |
| LATENCY | whole request p50 in the model's colour, on to p95 faded, against the slowest p95 |
| TOOLS | run time against the longest, in the accent |
| CODE | lines added (ok) then removed (warn), against the repo with the most |
| ACTIVE NOW | context against a 1M window, in the model's colour, warn from 850k |
| INSIGHTS | the section's figure against its largest, in the accent, warn past a threshold |

## TODAY BY

Where the day's spend went, one dimension at a time: a whole divided into its parts.

- Under the dimension toggle, a donut of the day's spend on the left and the ranked list of every
  value beside it. The four largest values take a slice each, in `--m-1` to `--m-4` by rank; every
  value after them, the row the server merges a long split's tail into included, is one "other"
  slice in `--m-5`. The colours go by rank whatever the dimension,
  so two models of one family are two colours (`breakdown_view.h` `donut_view`, `slice_colour`).
- The ring starts at twelve o'clock and runs clockwise, a gap of the page's colour between two
  slices. One value is a whole ring; an unknown amount, or nothing spent, is the ring's track. The
  day's total sits in the middle at 60 px (`font_fig_lg`), compact when it runs past the hole.
- The list is as wide as its rows need, and the donut as large as the rest allows, up to the body's
  height, never under 560 px (`donut_side`): past that the longest names end in "…". The list is
  the donut's height, top and bottom level with it, its rows bands filling that height with a rule
  between two rows. The type is as large as a row's height allows (`list_size`): rows of 72 px or
  more, a name at 26 px and its spend at 40; of 42 px or more, both at 26; shorter, both at 20
  (a full list of sixteen). In a row the swatch, the name, the spend and the share sit on one
  baseline, the swatch on the middle of the name's lowercase letters.
- The page steps through the dimensions by itself while it shows: from repo when it comes up, in
  the toggle's order, its show time split evenly across the seven (8 s each when it has none,
  never under 3 s: `breakdown_step_ms`). An open row, a pop-up or the pause button holds it
  (`rotation.h` `steps_held`); a tap on a dimension stops it until the page comes up again. A swipe
  to the page holds the page, and its steps go on. The next dimension
  is read while the one before it stands still (`breakdown_next`), so a step paints once, from what
  is already in (`breakdown_kept`). A step comes up as a page does (`breakdown_go.yaml`): drawn whole
  with a bare ring, then the donut sweeps in.

## Type

- Figures (money, counts, percentages, times) and axis labels (hours, dates, scale values) are
  JetBrains Mono, so they line up as they change.
- An axis label is centred on the column or cell it names. A month label starts at its first
  week's column.
- Names and prose are Inter, in lists too: a detail panel's name columns are Inter and its figure
  columns mono, at one line pitch so each line stays level.
- Claim-code characters are JetBrains Mono, centred in their cells.

## LVGL draws it

What a frame may cost, how charts are drawn once into images, and which motion is allowed: [ADR-003](../../docs/adrs/003-d1001-draw-once-animate-cheap.md). Read it before changing how a page draws or moves.

Each screen is built from LVGL's own widgets, which LVGL draws antialiased, but for the stacked
area charts and ACTIVE NOW's context chart, which our code draws:

- Bars, lines and gridlines are LVGL charts (`lv_chart`, `lv_charts.h`): TRENDS' stacked bars and
  7-day average, MONTH's bars. Each is drawn once into a picture in PSRAM, LVGL's snapshot of it
  (`picture.h` `picture_take`), and rises by uncovering it from the foot.
- Heatmap cells are LVGL objects with rounded corners (`heat_cells`).
- Stacked areas (SPARK, HEADER, HOSTS) are drawn by our code (`area_render.h`), column by column
  in one pass, into one opaque RGB565 picture in PSRAM: the track, each band's fill (the spark's
  fading down the chart, HOSTS' flat), the glow over the highest band's edge, each band's top as a
  2 px line antialiased by how much of each pixel it covers, and HOSTS' swap dashed over them, a
  point every few pixels joined straight. On the device LVGL's own lines and blended fill images
  cost 17 and 26 ms of a 49 ms HOSTS chart (ADR-003). The levels (`area_levels.h`) are the
  spark's smooth curves (`spark_chart.h` `spark_tops`) and HOSTS' tops (`host_view.h`
  `host_tops`, in single-precision floats, which the P4 does in hardware). The page shows the
  picture (`area_chart.h` `area_paint`): a frame copies it, and a chart fills in from the left by
  uncovering it. A chart drawn from the same data, size and colours keeps its picture.
- A HOSTS machine that has sent nothing for 15 minutes (`reporting` false, docs/API.md) says "off"
  in place of its CPU and memory figures and sorts after the others by either; one measure that stopped
  while its others go on shows "–", and sorts last by it, once its newest point is that old, or one
  bucket old at a longer span (`host_view.h` `figure_since`), as the web page's; every HOSTS chart
  and swap line is blank between two points with a bucket missing between them, as the web page's.
- HOSTS' show/hide buttons stay clear of the sort buttons beside them: with many hosts their
  padding shrinks, then their names end in "..." (`host_view.h` `host_button_fit`).
- ACTIVE NOW's context chart, over its table as web Today's: each active agent's context over the
  last hour (the sessions answer's `context`, a point a minute), a line per agent in its model's
  colour, a subagent's thinner, dashed and faded, broken where more than 4 minutes pass between two
  points, a compaction showing as the line's drop; the scale from 0 to a round value at or above
  the highest point (never below 100k), dashed gridlines at its top and middle labelled in a
  gutter right of it, and the dashed 85% warning level once the scale reaches it
  (`sessions_view.h` `context_plot`). Our code draws it the same way, column by column into one
  RGB565 picture (`context_render.h`, shown by `context_chart.h`), filling in from the left.
- TODAY BY's donut is drawn by our code too (`donut_render.h`), in one pass into one opaque RGB565
  picture: each pixel's slice from its "diamond angle" (a division, no trigonometry), a square root
  only on the ring's two edges, the edges and the gaps antialiased by how much of the pixel they
  cover. It sweeps in clockwise from twelve o'clock over its bare track, as the page comes up and at
  each step (`donut_chart.h`): the finished donut waits off screen, and each frame copies the part
  the sweep passes and redraws only that part's box (`donut_sweep`). The same slices keep their
  picture. Apart from these charts, nothing on a page is painted pixel by pixel.
- Every font is 4 bits per pixel (`bpp: 4` in `common/fonts.yaml`), so text is antialiased.

## Motion

As the web page's (`input.css`, "Motion"), a page draws itself in once, as it comes up, and its
refreshes animate nothing (`motion.h`; `rotation_show` sets `entering()` around that paint): charts
fill in from the left, TODAY BY's donut sweeps round, each row's bars grow to their length in 160
ms, 120 ms after the row above, so the rows build out top to bottom whatever their lengths (the data
only: a bar's track, the 100% behind it, stands still from the first frame), a chart's bars rise, heatmap cells
appear by value, highest first, as luxwx's calendar plays "Rain High" (`motion_queue.h`
`rain_delays`: over 1 s in 50 ms batches), each at its full colour, so each is drawn once. Only the data moves: cards, frames, gridlines and
labels are still from the first frame, so a page reads as its charts drawing in, not as a slow
load. Only the page coming up animates: TRENDS, WHEN and DAYS share one paint, and each animates
its own section only (`motion_queue.h` `EntryScope`). The animations start once the page is
painted and drawn whole once, held at their start (`page_settle.yaml`, `screen N: paint P ms, first
frame F ms, read R ms`). A page's figures are read before it shows: while a page stands still, the
pages either side of it are read as their figures reach their cadence (`read_ahead.h`), and one
shown with figures under twice its cadence old shows them at once, reads nothing on its way in, and
reads again no sooner than 5 s after. One with older figures, or none, is read first, for up to 1.5 s,
and its animations start with the answer. An answer that comes while animations run is painted after
them. And each page logs the frames they draw (`screen N: entry X ms, F frames (fps),
longest L ms, drawing B ms, longest gap G ms`: the gap is from one frame drawn to the next). The display keeps each screen's latest first frame and entry window, its
latest show's paint and the longest any paint held the loop while it was up (`page_frames.h`), and
sends them in its telemetry as `page_frames`: the only timings that are the device's. `make
host-bench` logs the same lines, without the gap, for every usage page in the simulator, then times full redraws of
the still page with the glow and without (`host_bench.h`). The build machine draws some 20 to 25
times faster than the P4, so its times are not the device's: `make bench-calibrate FW=<build>
DEVICE_FRAMES=<json>` (what `make device-frames` prints, at the repository's root) runs the bench on a released build's commit and divides that release's
`page_frames` by it, per screen, into `bench/device.json`, and `host-bench` then prints each
screen's estimated device first frame and fps, flagging any below 30 (`tooling/bench_device.py`).
The estimate carries a change's share and the pages' order, not exact device times.
The live marker and its dot breathe while the figures are live (2.8 s,
down to 55%) and hold still when stale.

## Colour

Every colour comes from the palette GET /config sends (the web page's `themes.css`): dim for labels,
text for values, accent for the headline figure, ok and warn for state.

- A usage page's background, rules, dim text, text, brand mark and cards are shared LVGL styles,
  one per role (`th_page`, `th_rule`, `th_dim`, `th_text`, `th_accent`, `th_accent_2`, `th_card`,
  `th_glow` in `common/d1001/style_definitions.yaml`). A widget
  carries its role's style in its page's YAML (`styles: th_dim`, or `styles: [flat, th_rule]`)
  and names no colour of its own. When a new palette arrives, `apply_theme` (`theme_styles.h`)
  sets each style once and every widget carrying one repaints.
- A colour that depends on the figure (a model's colour, the accent, live in ok or stale in warn)
  is set by the page's paint script from the palette.
- A chosen button (a range, a measure, a span, a shown host), in every theme, is filled as the web
  page's `.toggle .on`: the accent running into 45% of it mixed with accent-2, labelled in the
  page's colour (`theme_styles.h` `paint_choice`).
- TRENDS filters as the web page does: a repo row under the range buttons ("all", then the range's
  repos), the chips of the filters chosen (a tap takes one out) with "clear all", and the "filter"
  button opening a panel over the page with a row per other dimension (`web_filters.yaml`). The
  values are the answer's `filter_values`, most spent first, at most 12 a row, the chosen ones
  always among them (`trends_view.h` `filter_group`).
- A dark theme takes the web's glow finish (input.css `data-finish="glow"`, which "auto" picks in a
  dark scheme), through the same styles: the page's top tinted with the accent (`th_page`), cards
  edged in the accent and haloed (`th_card`), bars and the brand mark haloed (`th_glow`), and the
  area charts haloed over their top edge (`area_chart.h`: painted with the highest band's fill, two
  faint bands with a soft edge). A light
  theme stays flat.

So the screen follows the display's pack and scheme, the status pages (setup, claim, updating,
reconnecting and the rest) too: they carry the same styles, which hold Ember dark until the first
palette arrives, so a status page shown before the display has a config is Ember dark. Their
icons and figures in the accent or the warn colour carry `th_accent_text` or `th_warn_text`, and a
label on an accent fill `th_on_accent_text` (the page's colour, as a chosen button's). The one
colour of their own is the white behind a QR code, so it scans.
- The pop-ups (the WiFi form, `modal_wifi.yaml`; the recent errors, `modal_errors.yaml`; the display
  panel the gear opens, `modal_settings.yaml`) are cards on a dimmed page as a table row's detail
  (`web_detail.yaml`): the title dim and uppercase, fields and buttons outlined in the rule
  (`th_outline`) as the web page's outlined fields and toggles, the primary action or the chosen
  choice filled in the accent as a chosen button, a slider's track in the rule and its fill and knob
  in the accent, the keyboard's keys in the rule colour with its mode keys outlined. An open pop-up
  holds the rotation. `-s host_detail wifi`, `errors` or `settings` draws one.

## The display panel

The gear in the top bar (`chrome.h`, beside the pause button) opens the display panel
(`modal_settings.yaml`, its logic in `settings_panel.h`): this display's brightness and theme,
changed at the desk and saved to the server (`PATCH /api/v1/devices/{id}/settings`, docs/API.md), so
Admin shows the change and the next settings read keeps it.

- The slider sets the level of the hours it is in, the day's or the night's, from 0 (off) to 100;
  the backlight follows as it moves (never darker than 5%, so the panel stays readable), and the
  level is saved when it is let go. Admin sets the night hours and what they do, and the line under
  the slider names them. While a tap has the pages open over the night clock, it sets the day's level,
  the one the screen shows.

## Brightness and the night

The backlight follows the config's schedule (`rotation.h` `brightness_at`, `rotation_tick.yaml`):
the day level, or in the night hours what `night_mode` says: dim (the night level), off (dark), or
the clock at the night level. A level of 0 is off. A dark screen is covered by the wake shield
(`wake.h`): a touch on it lights the screen at the day level for 30 s from the last touch, and only
wakes it (it presses nothing and is not a swipe). The pages keep turning and reading in the dark, so
the figures are current when it lights.

## Insights

INSIGHTS (page id `insights`, `page_insights.yaml`, `insights_view.h`) is a desk glance at the web's
Insights over the last day, from `GET /api/v1/usage/insights`: what needs a look (Today's alert
lines, in warn, at most three, the last saying how many more), then four web sections two by two:
HOOKS by time with their runs beside, TOOLS by runs with their failures beside (in warn past the
threshold), SUBAGENTS (agent types) by runs with a typical run beside, and SKILLS by times used. Each
section shows as many rows as its table holds, the last saying how many more, each over a bar
against the section's largest; a row past its threshold is in warn. The day's compactions are in the
top bar's aside. It is offered by choice in a playlist and reads every 60 s. The context chart stays
on the web and on ACTIVE NOW.

## The clock

CLOCK (page id `clock`, `page_clock.yaml`, `clock_view.h`) is the time as large as the panel holds
it (`font_clock`, JetBrains Mono, so the digits stay put as they change), AM or PM beside it in a 12h
clock, the date under it, and today's and this month's spend at the foot from the overview read. In
a playlist it is a usage page like the others. In the night hours with night_mode `clock` or
`red_clock` (`rotation.h` `night_clock_at`) the display shows it alone over the usage pages (never
over a status page): the top bar and the chrome hidden, no turning and no swipe, the overview read
every 5 minutes; at the night end the rotation comes back where it was. A touch on it opens the pages
at the day level, as by day (they turn, swipe and read, with the chrome), and presses nothing; five
minutes after the last touch the clock is back (`night_clock_tick`, `NIGHT_OPEN_MS`), and no setting
has changed. A clock at a night level of 0 is dark: its first touch lights it, the next opens the
pages. `red_clock` draws it all in
one red on black (`clock_view.h` `CLOCK_RED`, dimmer for the date and labels), a bedside clock's
colour, whatever the theme. `-s host_night clock` or `red_clock` draws the night clock.

The digits are centred over the date. Before 10 in a 12h clock an unseen label as wide as the AM or PM
stands left of them (`clock_balance`); from 10 on, the time and its AM or PM fill the panel's width.

Each place of the time (`clock_view.h` `clock_places`) is its own label in a box its own size, so a
minute redraws only the digits it changes. That is one digit, 115 k px of the panel's 1,024 k, from
22:41 to 22:42. The face's colours are set only when it turns red or back. `make host-redraws`
counts what each second redraws in all three looks and fails when a still second redraws anything or
a minute more than its digits (ADR-003).

### The flip clock

With the display's `clock_flip` setting on (GET /config, `clock_view.h` `clock_flip`; off unless the
config says true), the face is a vintage split-flap clock (`flip_card.h`). Each digit sits on a card
split across its middle by a line in the page's colour. A digit that changes flips in `FLIP_MS`
(360 ms): the old digit's top half falls to the split, speeding up, then its bottom half gives way to
the new one's, slowing as it lands (`flip_edges`). The hour always has two
digits (03:24 AM), so all four cards stand and fill the face. Only a digit becoming another flips; a
place that fills or empties and the page coming up are drawn in place. Digits that change
together flip together.

- **The look.** The cards are the theme's panel lifted 8% towards its text, or dark red in the red
  clock. They stand `FLIP_GAP` apart, and the colon's place gives up those gaps, so the face is as
  wide as without the cards and a 12h face keeps its AM or PM whole.
- **How it moves.** As ADR-003 allows, the flip only moves what is drawn. Two covers over the card
  hold the old digit's halves, and each frame sets a cover's position and height and moves its
  label. No glyph is scaled or re-rasterised, and each frame redraws at most the boxes of the digits
  that flip.
- **Its numbers.** The device logs each flip (`screen 25: flip … ms, N frames (F fps), longest …`)
  and sends its window in telemetry's `page_frames` (`flip_ms`, `flip_frames`, `flip_longest_ms`,
  `flip_drawing_ms`). `make host-redraws` runs the flip face too and fails when any one frame of a
  flip redraws more than its digits. `make host-flip` (with `FLIP_NIGHT=red_clock` for the red
  clock) records the flips as pictures, and `-s host_flip 1` draws the flip face
  (`-s host_clock_at 283` at 03:24 AM).
- The pack and dark/light save at once; the palette the server answers with repaints every page.
- WiFi and Recent errors open those pop-ups, so a running display reaches the WiFi form.
- The foot says whether the last change was saved; one that was not goes to the recent errors.

## Status pages

The setup and status pages carry the usage screens' top bar (`chrome_header.yaml`, built as
`web_top.yaml`): the same brand, title, styles and places, with the date and time where a usage
screen shows its live marker. They fill the page under it (y 60–756) with cards laid out by flex:
one message card (`status_message.yaml`), the two WiFi cards (`status_wifi.yaml`), SETUP's two
cards, CLAIM's code cells over its how-to card. A card's content is a column centred in it.
