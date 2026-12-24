#pragma once
// The simulator's bench (d1001-host.yaml -s host_bench 1, make host-bench): what LVGL's drawing
// costs on each page, measured with the device's own drawing code on the build machine. It starts a
// page's entry animations as rotation_show does and logs their frames with the device's line, then
// times full redraws of the still page. Each frame and redraw is timed by this thread's CPU time,
// not the clock, so other work on a shared build machine does not inflate it. The build machine is
// faster than the P4, so its times are not the device's: make bench-calibrate scales them by the
// device's own (tooling/bench_device.py).

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <vector>

#include "esphome/core/log.h"
#include "motion.h"
#include "theme_styles.h"

namespace luxtokens_ui {

// The dark theme without its glow: the halo off cards, bars and charts (-s host_glow 0).
inline void glow_off(lv_style_t *card, lv_style_t *glow) {
  lv_style_set_shadow_opa(card, LV_OPA_TRANSP);
  lv_style_set_shadow_opa(glow, LV_OPA_TRANSP);
  chart_glow() = 0;
  lv_obj_report_style_change(card);
  lv_obj_report_style_change(glow);
}

// This thread's CPU time, in microseconds: drawing is single-threaded, so it is what the drawing cost.
inline int64_t cpu_us() {
  timespec t;
  clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
  return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

// How many full redraws the bench times once the entry has run.
static const int BENCH_REDRAWS = 5;

struct Bench {
  bool started = false, done = false;
  int screen = 0;
};

inline Bench &bench() {
  static Bench b;
  return b;
}

// Draws the page whole, then starts its entry animations, as rotation_show does after its paint,
// with the frame window open over their span.
inline void bench_start(int screen) {
  lv_display_t *disp = lv_display_get_default();
  // The window opens and closes by the clock (its span); each frame is timed by CPU time.
  lv_display_add_event_cb(disp,
                          [](lv_event_t *e) {
                            frame_window().frame_start((uint32_t)(cpu_us() / 1000));
                            frame_redraws((lv_display_t *)lv_event_get_target(e), millis());
                          },
                          LV_EVENT_REFR_START, nullptr);
  lv_display_add_event_cb(disp, [](lv_event_t *) { frame_window().frame_end((uint32_t)(cpu_us() / 1000)); },
                          LV_EVENT_REFR_READY, nullptr);
  lv_refr_now(nullptr);
  frame_window().start(screen, millis(), motion_queue().span());
  motion_flush();
  bench().started = true;
  bench().screen = screen;
}

// The longest of `times` and its median, in microseconds.
inline void bench_spread(std::vector<long> times, long &median, long &longest) {
  std::sort(times.begin(), times.end());
  median = times.empty() ? 0 : times[times.size() / 2];
  longest = times.empty() ? 0 : times.back();
}

// The entry recorded as pictures (-s host_frames 1, make host-frames): the screen every
// FRAMES_EVERY_MS from the entry's start to its end, each a PPM named for its time in the entry,
// in FRAMES_DIR. LVGL's snapshot draws the screen as it stands at that moment, animations included,
// so the pictures show what the device shows at each step, at any frame rate.
static const uint32_t FRAMES_EVERY_MS = 50;
static const char *const FRAMES_DIR = "/config/.esphome/frames";

// The screen as it stands, saved as a PPM at `path`.
inline void save_screen(const char *path) {
  lv_draw_buf_t *buf = lv_snapshot_take(lv_screen_active(), LV_COLOR_FORMAT_RGB888);
  if (buf != nullptr) {
    if (FILE *f = std::fopen(path, "wb")) {
      const uint32_t w = buf->header.w, h = buf->header.h;
      std::fprintf(f, "P6\n%u %u\n255\n", (unsigned) w, (unsigned) h);
      std::vector<uint8_t> row(w * 3);
      for (uint32_t y = 0; y < h; y++) {
        const uint8_t *src = buf->data + (size_t) y * buf->header.stride;
        for (uint32_t x = 0; x < w; x++) {  // LVGL's RGB888 is blue, green, red
          row[x * 3] = src[x * 3 + 2];
          row[x * 3 + 1] = src[x * 3 + 1];
          row[x * 3 + 2] = src[x * 3];
        }
        std::fwrite(row.data(), 1, row.size(), f);
      }
      std::fclose(f);
    }
    lv_draw_buf_destroy(buf);
  }
}

inline void bench_frame(uint32_t now) {
  static uint32_t next = 0;
  static bool done = false;
  FrameWindow &fw = frame_window();
  if (done || !bench().started) return;
  const uint32_t at = now - fw.from;
  if (at < next) return;
  char path[96];
  std::snprintf(path, sizeof(path), "%s/screen-%d-%04u.ppm", FRAMES_DIR, bench().screen, (unsigned) next);
  save_screen(path);
  if (next >= fw.span) done = true;
  next += FRAMES_EVERY_MS;
}

// Once the entry has run: its frames (the device's line), then the still page redrawn whole
// BENCH_REDRAWS times; then the simulator exits.
inline void bench_tick(uint32_t now) {
  Bench &b = bench();
  if (!b.started || b.done) return;
  FrameWindow &fw = frame_window();
  if (fw.open && !fw.due(now)) return;
  if (fw.open) {
    fw.open = false;
    ESP_LOGI("rotation", "screen %d: entry %u ms, %u frames (%u fps), longest %u ms, drawing %u ms", fw.screen,
             (unsigned) fw.span, (unsigned) fw.frames, (unsigned) fw.fps(), (unsigned) fw.longest,
             (unsigned) fw.busy);
    ESP_LOGI("rotation", "screen %d: a frame redraws %u px on average, the most %u px within %dx%d at %d,%d, %u ms in",
             fw.screen, (unsigned) fw.px_per_frame(), (unsigned) fw.most_px, (int) fw.most_w, (int) fw.most_h,
             (int) fw.most_x, (int) fw.most_y, (unsigned) fw.most_at);
  }
  std::vector<long> times;
  for (int i = 0; i < BENCH_REDRAWS; i++) {
    int64_t t0 = cpu_us();
    lv_obj_invalidate(lv_screen_active());
    lv_refr_now(nullptr);
    times.push_back((long)(cpu_us() - t0));
  }
  long median = 0, longest = 0;
  bench_spread(times, median, longest);
  ESP_LOGI("bench", "screen %d: redraw median %ld us, longest %ld us (%d redraws)", b.screen, median, longest,
           BENCH_REDRAWS);
  b.done = true;
  std::exit(0);
}

}  // namespace luxtokens_ui
