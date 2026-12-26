# ADR-003: The D1001 draws each chart once, and its motion only moves what is already drawn

- **Status:** Proposed (accepted once its measurements on a dev display back each point)
- **Date:** 2026-12-09
- **Deciders:** the owner
- **Supersedes:** —
- **Superseded by:** —
- **Related:** [ADR-002](002-d1001-screens-own-design.md) (the display's own design) · `firmware/d1001/DESIGN.md` ("LVGL draws it", "Motion") · LUXTOKENS-118 (charts on `lv_chart`), LUXTOKENS-120 (frame timings), LUXTOKENS-123 (internal RAM), LUXTOKENS-124 (HOSTS)

## Context

The reTerminal D1001 is an ESP32-P4 at 360 MHz with no GPU for LVGL.

- LVGL 9 draws every pixel in software, on one core and in one draw unit.
- The P4's PPA only rotates each finished band onto the portrait panel.
- A full landscape frame is 1280 × 800 RGB565, 2 MB, and it passes through PSRAM.

What a frame costs depends on what is drawn, not on how much data it shows:

- **Cheap:** filling a rectangle, copying an image, text, and an opacity or clip over an image.
- **Expensive:** antialiased lines, a triangle or rectangle with a gradient, shadows, blur, rounded masks, and a layer with its own opacity. Each is a per-pixel mask pass.

Measured on the device (USB logs, 2026-12-09):

- **HOSTS:** up to 18 stacked-area charts, each fill drawn as a gradient triangle per segment. Its first frame took 2267 ms and blocked the loop, touch included, for 2.5 s. Its reveal re-rasterised every chart each frame and moved in visible blocks.
- **Other pages:** first frames of 146–223 ms, and entry motion between 23 and 75 fps.

The owner's rule, 2026-12-09:

- "it wold be nice to always build greatest UX/UI with the cheapest effort"
- "I'm not sure why any of these are heacy when they are just graphs"

The memory side (LUXTOKENS-123) matters too:

- This build has `CONFIG_SPIRAM_USE_MALLOC` off, so `malloc` and `new` use only internal RAM, and TLS, the WiFi link and every usage answer live there.
- A 250 KB draw buffer moved there made the display restart.

## Decision

1. **Budgets, measured on the device.** Every page must:

   - draw its first frame in **≤ 250 ms**;
   - run its entry motion at **≥ 30 fps**;
   - never hold the loop for more than one frame's budget.

   A page is done when the device's "first frame" and "entry" log lines, or its telemetry `page_frames`, show it within budget on a dev display. The simulator's estimate ranks changes and never stands in for the device.

   - An entry left before its animations end (a swipe) is logged as such, over the time the page was shown: the next page's frames are never counted as its motion.
   - A paint runs on the loop, and every paint script times itself (`page_frames.h` `PaintHold`): `page_frames` carries each screen's `paint_ms` (its latest show's) and `paint_longest_ms` (the longest of any paint while it was up), and `gap_ms`, the longest time between two frames of its motion, which a frame's own drawing time does not show. TRENDS, TODAY and ACTIVE NOW log each paint's sections (`paint N ms on screen S: cards …, chart …`), so the part that holds the loop is named before it is changed.
   - A paint that fills several pages (TRENDS, WHEN and DAYS share one) draws only the page on screen while one of them is shown (`trends_paints`): each is painted again as it comes up.

1. **The documented settings first.** Before any drawing change, the build takes the settings Espressif and LVGL document for the P4, each measured on the device:

   - `CONFIG_COMPILER_OPTIMIZATION_PERF` (LVGL: up to 30 % faster overall);
   - `CONFIG_CACHE_L2_CACHE_256KB`;
   - `CONFIG_LV_ATTRIBUTE_FAST_MEM_USE_IRAM`;
   - the internal-RAM draw buffer above.

   LVGL's PPA draw unit (`LV_USE_PPA`, experimental) and a second software draw unit are tried after those, each kept only if the device shows the gain.

1. **Draw once, show many** (this repo's design, which no Espressif or LVGL guide prescribes: each page keeps it only where the device's numbers show it pays). Anything built from expensive primitives is rendered once, off screen, into an image in PSRAM:

   - charts and their fills, gradients, glows and halos;
   - heat cells with rounded corners.

   The page shows that image. It is drawn again only when its data, its size or the theme changes, never per animation frame. A bar chart is still built by `lv_chart`, and `lv_snapshot` turns it into the image.

   A stacked area chart is a function of x, so our code draws all of it, column by column in one pass, into one opaque RGB565 image: the track, each band's flat or faded fill, the glow over its top edge, each band's line (antialiased by how much of each pixel it covers) and the dashed line. Measured on the device, LVGL's antialiased lines cost 17 ms and its blended fill images 26 ms of a 49 ms HOSTS chart, and its triangles a mask pass per pixel. LVGL draws every label.

1. **Motion moves only what is already drawn:** an image's clip (a chart filling in from the left), a part of a finished picture copied over the one on screen (the donut sweeping round), its opacity, its position, or a plain rectangle's size (a bar growing).

   - No animation re-rasterises a chart, a gradient or a mask on each frame.
   - Motion that cannot be done this way is not done. The page draws in place.
   - Motion has the loop to itself. It starts once the page's first full frame is on screen, because LVGL counts an animation's time from its start, and an answer that arrives while it runs is parsed and painted after it.
   - What a page shows is read before it comes up, so it is painted once on its way in (`read_ahead.h`).

1. **Memory by role.**

   - The draw buffer belongs in internal RAM, as Espressif measures it: a buffer of 10–25 % of the screen there is faster than any in PSRAM.
   - That is safe only when the heap can spill into PSRAM. `CONFIG_SPIRAM_USE_MALLOC` is turned on, so `malloc` and `new` fall back to PSRAM once internal RAM runs short.
   - TLS does not use `malloc`: its own setting is turned to PSRAM too (`CONFIG_MBEDTLS_EXTERNAL_MEM_ALLOC`), because each connection takes a 16 KB buffer in one piece and an update's download is a second connection.
   - Every large buffer the firmware itself allocates goes to PSRAM explicitly (`heap_caps_malloc(…, MALLOC_CAP_SPIRAM)`): chart images and answer bodies.

1. **The simulator runs what ships.** `host-bench` measures with the theme's glow on and the same draw path as the device: same images, same motion, and the same LVGL options the device has.

   - Its device estimate scales each page by what that page cost on a released build (`bench/device.json`). A page that draws differently since (a chart drawn into a picture instead of as triangles) breaks that scale: its estimate holds again only once `make bench-calibrate` has run on a build whose device numbers include it.
   - Each entry logs what its frames redraw (`a frame redraws N px on average, the most M px …`) on the device and in the simulator. That count, unlike a time, is the same on both.
   - `make host-frames SCREEN=<n>` records a page's entry as pictures, every `FRAME_MS`, so the order and timing of its motion can be looked at.

1. **Each primitive is chosen by its cost.** Before a page uses an expensive primitive, `firmware/d1001/DESIGN.md` names what it costs, and the page's device numbers justify it.

## Consequences

- The charts (HEADER, SPARK, HOSTS, TRENDS, MONTH, ACTIVE NOW's context chart) and the heatmaps draw into images, with their look unchanged.
  - An area chart's image is its width × height × 2 bytes (RGB565), a bar chart's × 4 (ARGB8888), in PSRAM. HOSTS' 18 charts share the area of its rows, at most about 1.8 MB of the 32 MB.
  - A refresh redraws only the charts whose data changed: a chart drawn from the same size, data and colours as its picture keeps it (`area_levels.h` `area_paint_key`).
- A page that stands still redraws nothing, and a change redraws only what changed. A paint sets a label's text, a style or a size only when the value differs, because LVGL redraws whatever it is set on. CLOCK draws each digit in a box of its own, so a minute redraws only the digits it changes. `make host-redraws` counts what CLOCK redraws each second and fails on anything more.
- HOSTS keeps a smooth reveal: a clip moving over 18 finished images.
- The flip clock (CLOCK with `clock_flip` on) flips a digit by moving and shrinking two covers that hold the old digit's halves. It never scales a glyph, and each frame redraws at most the digits that flip. Its frames are logged and sent in `page_frames` (`flip_ms`, `flip_frames`, `flip_longest_ms`), and it is kept once the device shows them within the entry budget.
- A page that misses its budget on the device is a bug in the display's own work, fixed before anything else on the display.
- `DESIGN.md`'s "LVGL draws it" and "Motion" describe the images and the motion this ADR allows. `host_bench.h` and `bench/device.json` measure that path.
