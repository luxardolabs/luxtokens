#pragma once
// The simulator's redraw count (d1001-host.yaml -s host_redraws 1, make host-redraws): how much of
// the screen LVGL redraws each second while a page stands still, and on the seconds its clock moves
// on. Each second the page is painted again as the device paints it (rotation_tick paints CLOCK
// every second; refresh_chrome runs every second on every page), and the areas LVGL marks for each
// frame (LV_EVENT_REFR_START) are summed. A still second redraws nothing, and a minute no more
// than the digits it changes: what is redrawn beyond that costs the loop for no change on the
// screen, and on a page of large type shows as a flash.

#include <cstdint>
#include <cstdlib>
#include <cstring>

#include "esphome/core/log.h"
#include "clock_view.h"
#include "host_bench.h"

namespace luxtokens_ui {

// Minutes the simulator's clock (paint_clock's fixed time) is moved on.
inline int &host_clock_minutes() {
  static int m = 0;
  return m;
}

struct RedrawCount {
  uint64_t px = 0;
  uint64_t most = 0;  // the frame that redrew the most
  uint32_t frames = 0;
  int32_t x1 = INT32_MAX, y1 = INT32_MAX, x2 = INT32_MIN, y2 = INT32_MIN;
  void reset() { *this = RedrawCount(); }
};

inline RedrawCount &redraw_count() {
  static RedrawCount c;
  return c;
}

// What each second of the count does to the clock, and how many of its digits that changes:
// nothing (still), or a move to a minute. The first two seconds let the page's first paint settle
// (the top bar's WiFi and battery glyphs are set as the simulator's sensors first report), and are
// not judged.
struct RedrawStep {
  const char *what;
  int minutes;  // host_clock_minutes for the second; -1 leaves it
  int digits;   // the digits the move changes
};

// 22:41 still for three seconds, then 22:42 (one digit), 22:59 (two) and 23:00 (in 12h 10:59 to
// 11:00, three).
static const RedrawStep REDRAW_STEPS[] = {
    {"settle", -1, 0}, {"settle", -1, 0}, {"still", -1, 0},  {"still", -1, 0},
    {"still", -1, 0},  {"minute", 1, 1},  {"minute", 18, 2}, {"minute", 19, 3},
};
static const int REDRAW_SECONDS = sizeof(REDRAW_STEPS) / sizeof(REDRAW_STEPS[0]);

inline void redraws_listen() {
  lv_display_add_event_cb(
      lv_display_get_default(),
      [](lv_event_t *e) {
        lv_display_t *disp = (lv_display_t *)lv_event_get_target(e);
        RedrawCount &c = redraw_count();
        bool any = false;
        uint64_t frame = 0;
        for (uint32_t i = 0; i < disp->inv_p; i++) {
          if (disp->inv_area_joined[i]) continue;
          const lv_area_t &a = disp->inv_areas[i];
          frame += lv_area_get_size(&a);
          c.px += lv_area_get_size(&a);
          c.x1 = a.x1 < c.x1 ? a.x1 : c.x1;
          c.y1 = a.y1 < c.y1 ? a.y1 : c.y1;
          c.x2 = a.x2 > c.x2 ? a.x2 : c.x2;
          c.y2 = a.y2 > c.y2 ? a.y2 : c.y2;
          any = true;
        }
        if (any) c.frames++;
        if (frame > c.most) c.most = frame;
      },
      LV_EVENT_REFR_START, nullptr);
}

// The flip clock's flips as pictures (-s host_frames 1 with -s host_flip 1, make host-flip): the
// screen every FLIP_FRAME_MS for FLIP_MS and a frame past it, from each minute's paint, in
// FRAMES_DIR (host_bench.h) as flip-<second>-<ms>.ppm.
static const uint32_t FLIP_FRAME_MS = 40;

struct FlipFrames {
  bool on = false;
  int second = 0;
  uint32_t from = 0, next = 0;
};

inline FlipFrames &flip_frames() {
  static FlipFrames f;
  return f;
}

// Every few milliseconds while a minute's flip runs: the screen, when its next picture is due.
inline void redraws_frame(uint32_t now) {
  FlipFrames &f = flip_frames();
  if (!f.on || now - f.from < f.next) return;
  char path[96];
  std::snprintf(path, sizeof(path), "%s/flip-%d-%04u.ppm", FRAMES_DIR, f.second, (unsigned)f.next);
  save_screen(path);
  f.next += FLIP_FRAME_MS;
  if (f.next > FLIP_MS + FLIP_FRAME_MS) f.on = false;
}

// Once a second, from the page's first paint: logs the second just past ("redraws: screen N second
// S (still): P px in F frames within WxH at X,Y, the most M px a frame, limit L px"), with " OVER"
// when it redrew more than its limit, sets up the next second and paints the page with `paint`;
// exits after the last. A still second's limit is nothing. A minute's is `digit_px` for each digit
// it changes, over the second, or with the flip clock on (`flip`) in each of its frames, as a flip
// redraws each card over the frames it runs; it redraws nothing else.
template <typename Paint> void redraws_tick(int screen, uint64_t digit_px, bool flip, bool pictures, Paint paint) {
  static int second = -1;
  RedrawCount &c = redraw_count();
  if (second < 0) {
    redraws_listen();
  } else {
    const RedrawStep &step = REDRAW_STEPS[second];
    uint64_t limit = digit_px * (uint64_t)step.digits;
    bool judged = std::strcmp(step.what, "settle") != 0;
    bool over = judged && (flip && step.digits > 0 ? c.most > limit : c.px > limit);
    int32_t w = c.px ? c.x2 - c.x1 + 1 : 0, h = c.px ? c.y2 - c.y1 + 1 : 0;
    ESP_LOGI("redraws",
             "screen %d second %d (%s): %llu px in %u frames within %dx%d at %d,%d, the most %llu px a frame, "
             "limit %llu px%s%s",
             screen, second, step.what, (unsigned long long)c.px, (unsigned)c.frames, (int)w, (int)h,
             c.px ? (int)c.x1 : 0, c.px ? (int)c.y1 : 0, (unsigned long long)c.most, (unsigned long long)limit,
             flip && step.digits > 0 ? " a frame" : "", over ? " OVER" : "");
  }
  second++;
  if (second >= REDRAW_SECONDS) std::exit(0);
  c.reset();
  if (REDRAW_STEPS[second].minutes >= 0) host_clock_minutes() = REDRAW_STEPS[second].minutes;
  paint();
  if (pictures && REDRAW_STEPS[second].digits > 0) flip_frames() = {true, second, millis(), 0};
}

}  // namespace luxtokens_ui
