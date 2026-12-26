// A night with the clock on, second by second, on the display's own tick and touch handler: a tap opens
// the pages at the day level, they turn and swipe as by day, and the clock is back five minutes after
// the last touch, at the night level.
#include <cstdio>
#include <map>
#include <string>
#include <vector>

#include "lvgl.h"

// ── The panel's touch, as LVGL gives it
struct lv_point_t {
  int x, y;
};
struct lv_indev_t {
  lv_point_t at;
  int resets = 0;
};
static lv_indev_t finger;
static int event_code = 0;
static uint32_t clock_ms = 1000, touched_ms = 0;
static uint32_t millis() { return clock_ms; }
enum { LV_EVENT_RELEASED = 77 };
static lv_indev_t *lv_indev_active() { return &finger; }
static void lv_indev_get_point(lv_indev_t *i, lv_point_t *p) { *p = i->at; }
static void lv_indev_reset(lv_indev_t *i, void *) { i->resets++; }
static int lv_event_get_code(lv_event_t *) { return event_code; }
static uint32_t idle_ms(void *) { return clock_ms - touched_ms; }
#define lv_display_get_inactive_time idle_ms
#define ESP_LOGI(...) do {} while (0)

#include "common/d1001/answers.h"
#include "common/d1001/motion_queue.h"
#include "common/d1001/read_ahead.h"
#include "common/d1001/rotation.h"
#include "common/d1001/settings_panel.h"
#include "common/d1001/wake.h"

namespace luxwx_nvs {
static std::map<std::string, int> kept;
static int read_u8(const char *k) { return kept[k]; }
static uint32_t read_u32(const char *k) { return kept[k]; }
}  // namespace luxwx_nvs

static bool popup_up = false;
static bool chrome_up = false;
namespace luxtokens_ui {
static bool popup_open(std::initializer_list<lv_obj_t *>) { return popup_up; }
static void chrome_tick(bool usage, const Countdown &) { chrome_up = usage; }
}  // namespace luxtokens_ui

using namespace luxtokens_ui;

static int failures = 0;
static void expect(const std::string &got, const std::string &want, const std::string &what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what.c_str(), got.c_str(), want.c_str());
    failures++;
  }
}

// ── The display's ids
#define id(x) x
struct Script {
  int runs = 0;
  void execute() { runs++; }
};
static Script entry_log, render_screen, fetch_overview, paint_clock, rotation_read;
struct Source {
  int runs = 0;
  std::string asked;
  void execute(const std::string &source) { runs++, asked += source + " "; }
};
static Source source_fetch;
namespace luxtokens_net {
static bool usage_idle() { return true; }
}  // namespace luxtokens_net
static lv_obj_t *settings_modal = nullptr, *wifi_modal = nullptr, *error_modal = nullptr;
static bool device_disabled = false;
static int active_screen = 12;
static int over_clock = 0;  // pages and splits shown while the night clock is up
struct Go {
  std::string asked;
  void execute(int) { over_clock += rotation().night_clock, asked += breakdown_read().by + " "; }
};
static Go breakdown_go;
static long long day_start = 1796774400;  // 2026-12-09T00:00:00Z
static int start_hour = 23;
struct Now {
  long long timestamp;
  bool is_valid() const { return true; }
};
struct Ntp {
  Now now() const { return {day_start + start_hour * 3600LL + clock_ms / 1000}; }
};
static Ntp ntp;
static int lit_pct = -1;
struct Light {
  bool on = false;
  int pct = 0;
  void set_brightness(float f) { pct = (int)(f * 100 + 0.5f); }
  void perform() { lit_pct = on ? pct : 0; }
};
struct Backlight {
  Light turn_on() { return {true, 100}; }
  Light turn_off() { return {false, 0}; }
};
static Backlight backlight;
struct Show {
  void execute(int slot) {
    Rotation &r = rotation();
    over_clock += r.night_clock;
    r.index = (size_t)slot % r.slots.size();
    r.shown_at = r.read_at = millis();
    active_screen = r.slots[r.index].screen;
  }
};
static Show rotation_show;
static void tick();
struct Tick {
  void execute() { tick(); }
};
static Tick rotation_tick;
static void tick() {
#include "tick.inc"
}

static void touch(int code, int x, int y) {
#include "touch.inc"
  finger.at = {x, y};
  event_code = code;
  touched_ms = clock_ms;
  // The panel's on_touch (d1001.yaml): any touch holds the page.
  if (code == LV_EVENT_PRESSED) {
    rotation().held = true;
    rotation().held_until = millis() + TOUCH_HOLD_MS;
  }
  lv_event_t e;
  swipe(&e);
}
static void drag(int dx) {
  touch(LV_EVENT_PRESSED, 600, 400);
  touch(LV_EVENT_RELEASED, 600 + dx, 400);
}
static void tap() { drag(0); }
static void run(int seconds) {
  for (int i = 0; i < seconds; i++) {
    clock_ms += 1000;
    tick();
  }
}
static std::string look() {
  return "screen " + std::to_string(active_screen) + " at " + std::to_string(lit_pct) + "%" + (chrome_up ? ", chrome" : "");
}
static bool slider_sets_night() {
  DisplaySettings s;
  s.night_start = 22;
  s.night_end = 7;
  auto now = ntp.now();
#include "slider.inc"
  bool filled = s.night_now;
#include "slider_let_go.inc"
  if (s.night_now != filled) {
    std::printf("FAIL the slider let go sets other hours than it showed\n");
    failures++;
  }
  return filled;
}
// The night (or the day, from `hour`) with `pages`, once it has settled.
static void begin(const char *pages, int hour, NightMode mode, int night_level) {
  clock_ms += 7200000;  // every light and hold of the last scenario is long over
  start_hour = hour - (int)(clock_ms / 3600000);
  luxwx_nvs::kept = {{"bright_set", 1}, {"bright_day", 80}, {"bright_night", night_level}, {"night_start", 22},
                     {"night_end", 7}, {"night_mode", (int)night_mode_byte(mode)}};
  popup_up = false;
  rotation() = Rotation();
  rotation().slots = rotation_slots(pages, "", "");
  rotation().started = true;
  rotation().rotate_seconds = 30;
  rotation_show.execute(0);
  run(60);
}

int main() {
  begin("overview,sessions,requests", 1, NightMode::RedClock, 20);
  expect(look(), "screen 25 at 20%", "the night: the clock alone, dim");
  source_fetch.runs = 0;
  run(600);
  expect(look(), "screen 25 at 20%", "... and it stays");
  expect(std::to_string(source_fetch.runs), "0", "the clock alone reads no page ahead");
  int resets = finger.resets;
  tap();
  expect(std::to_string(active_screen) + " " + std::to_string(lit_pct), "12 80", "a tap opens the pages at once, at the day level");
  expect(std::to_string(finger.resets - resets), "1", "the tap presses nothing on the page it opened");
  run(1);
  expect(look(), "screen 12 at 80%, chrome", "the page has its dots and buttons");
  expect(std::to_string(slider_sets_night()), "0", "the brightness slider sets the level shown, the day's");
  drag(-300);
  expect(look(), "screen 13 at 80%, chrome", "a swipe turns the page");
  run(75);
  expect(look(), "screen 14 at 80%, chrome", "the pages turn by themselves after the touch's hold");
  run(224);
  expect(std::to_string(lit_pct), "80", "4 min 59 s after the last touch: open");
  run(2);
  expect(look(), "screen 25 at 20%", "five minutes after it: the clock, dim");
  expect(std::to_string(slider_sets_night()), "1", "the slider is the night's again");
  run(3600);
  expect(look(), "screen 25 at 20%", "... and it stays");

  // The night starts in the very second a page would turn, or TODAY BY step: the clock comes up and
  // neither is shown over it, whichever second of its half minute the page stands at.
  over_clock = 0;
  for (int offset = 0; offset < 30; offset++) {
    begin("breakdown,hosts", 21, NightMode::Clock, 20);
    breakdown_step_start(millis());
    run(offset);
    for (int s = 0; s < 3700 && !rotation().night_clock; s++) run(1);
    expect(std::to_string(active_screen), "25", "the night starts: the clock at once");
    run(1);
    expect(look(), "screen 25 at 20%", "... and alone, its next second");
  }
  expect(std::to_string(over_clock), "0", "no page and no split is shown over the clock as the night starts");

  // Each touch puts the clock's return off.
  tap();
  run(280);
  tap();
  run(280);
  expect(std::to_string(lit_pct), "80", "touched again at 280 s: open at 560 s");
  run(30);
  expect(look(), "screen 25 at 20%", "... and back after five minutes of no touch");
  drag(-300);
  expect(std::to_string(lit_pct) + (active_screen == 25 ? " clock" : " page"), "80 page", "a swipe on the clock opens them too");

  // The night ends with the pages open: they go on, and the next night starts with the clock.
  begin("overview,sessions", 6, NightMode::Clock, 20);
  run(3300);
  tap();
  run(400);
  expect(std::to_string(lit_pct) + (active_screen == 25 ? " clock" : " page"), "80 page", "past the night's end: the day");
  expect(std::to_string(rotation().night_open), "0", "no opening is kept into the day");

  // CLOCK in the playlist, where the rotation stands.
  begin("clock,overview", 1, NightMode::Clock, 20);
  rotation().index = 0;
  tap();
  expect(std::to_string(active_screen), "12", "a playlist's CLOCK is not what a tap opens");
  begin("clock", 1, NightMode::Clock, 20);
  tap();
  run(1);
  expect(look(), "screen 25 at 80%, chrome", "a playlist of CLOCK alone: it, as by day");

  // A night level of 0: the first touch lights the clock, the next opens the pages.
  begin("overview,sessions", 1, NightMode::Clock, 0);
  expect(look(), "screen 25 at 0%", "a night level of 0: dark");
  // The shield takes the touch as it goes down (wake.h), after the input's own handler.
  touch(LV_EVENT_PRESSED, 600, 400);
  wake().until = millis() + WAKE_MS;
  tick();
  touch(LV_EVENT_RELEASED, 600, 400);
  expect(look(), "screen 25 at 80%", "the first touch lights the clock");
  tap();
  expect(std::to_string(active_screen) + " " + std::to_string(lit_pct), "12 80", "the next opens the pages");
  run(302);
  expect(look(), "screen 25 at 0%", "dark again after");

  // A pop-up over the clock takes its own touches, and other nights have no clock to tap.
  begin("overview,sessions", 1, NightMode::Clock, 20);
  popup_up = true;
  tap();
  expect(look(), "screen 25 at 20%", "a touch on a pop-up is the pop-up's");
  begin("overview,sessions", 1, NightMode::Dim, 20);
  tap();
  run(1);
  expect(std::to_string(lit_pct), "20", "a dimmed night stays dim at a touch");

  // TODAY BY for 30 s: every split has its turn, about 4 s each, and none comes up as the page turns.
  begin("breakdown,hosts", 12, NightMode::Dim, 20);
  rotation_show.execute(0);
  breakdown_step_start(millis());
  breakdown_go.asked.clear();
  run(27);
  expect(breakdown_go.asked, "host model skill mcp effort user ", "TODAY BY: the last split is up before the page turns");
  expect(std::to_string(active_screen), "17", "... with the page still on");
  run(3);
  expect(std::to_string(active_screen), "18", "30 s: the page turns");
  expect(breakdown_go.asked, "host model skill mcp effort user ", "... and draws no split on its way out");

  // TODAY BY by day reads its next split ahead; paused, no step comes, and none is read.
  begin("breakdown,hosts", 12, NightMode::Dim, 20);
  breakdown_step_start(millis());
  rotation().paused = true;
  source_fetch.asked.clear();
  run(3);
  expect(std::to_string(source_fetch.asked.find("breakdown:") == std::string::npos), "1", "paused: no split read ahead");
  rotation().paused = false;
  run(1);
  expect(source_fetch.asked.substr(source_fetch.asked.size() - 15), "breakdown:host ", "let go: the next split");

  if (failures) return 1;
  std::printf("night_clock: all passed\n");
  return 0;
}
