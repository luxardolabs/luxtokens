// The usage pages' rotation: which screens each of GET /config's `pages` shows, in its order. A
// page stays until a swipe moves it (left the next, right the previous) or until it has shown
// its own show time (the config's page_show_seconds) or, without one, rotate_seconds when that is
// above 0; a touch holds it TOUCH_HOLD_MS more. Each of a page's screens shows that long. A
// page reads its usage route when it comes up and again every page_seconds (its refresh cadence)
// while it stays.
// And the backlight's level by time of day (the config's brightness schedule and night_mode), a
// touch waking a dark screen, and a tap on the night clock opening the pages. Plain C++ with
// no LVGL or ESPHome, checked by tests/test_rotation.cpp; rotation.yaml drives it.
#pragma once

#include <cstdint>
#include <cstdlib>
#include <string>
#include <utility>
#include <vector>

namespace luxtokens_ui {

// A touch holds the page this long (ms) before the rotation moves on.
static const uint32_t TOUCH_HOLD_MS = 60000;
// The cadence a page may ask for: shorter would read the server every few seconds, longer would
// leave its figures stale. rotate_seconds is held to the same bounds when above 0.
static const int PAGE_SECONDS_MIN = 5, PAGE_SECONDS_MAX = 3600;
// A page's own show time (page_show_seconds), as the server bounds it.
static const int SHOW_SECONDS_MIN = 1, SHOW_SECONDS_MAX = 3600;

// The page ids GET /config names by default (docs/API.md), in the server's order. The big cards
// (spark, now, month) show only when the config names them.
static const char *const PAGE_IDS[7] = {"overview", "sessions", "requests", "today", "breakdown", "hosts", "trends"};

// The screens (active_screen) a page id shows, in order; none for an id the firmware does not know.
inline std::vector<int> screens_for(const std::string &page) {
  if (page == "overview") return {12};  // the web page's Today header
  if (page == "sessions") return {13};
  if (page == "requests") return {14};
  if (page == "today") return {15, 16};
  if (page == "breakdown") return {17};
  if (page == "hosts") return {18};
  if (page == "trends") return {19, 20, 24};  // the chart, the hour heatmap, the calendar
  // The big cards (big_cards.h), each a screen of its own.
  if (page == "spark") return {21};
  if (page == "now") return {22};
  if (page == "month") return {23};
  // The clock (clock_view.h), as a playlist's page; the night clock shows it on its own.
  if (page == "clock") return {25};
  // The last day's hooks, tools, subagent types and skills (insights_view.h).
  if (page == "insights") return {26};
  return {};
}

// The page dots rotation_show makes: one per slot, so at least every screen of every page id.
static const int DOTS_MAX = 16;

// A screen the rotation shows (every usage page): the rotation, swipe and dots act only on these.
inline bool is_usage_screen(int screen) { return screen >= 12 && screen <= 26; }

// docs/API.md's defaults: overview 30, sessions 15, requests 10, the rest 60; a big card reads as
// often as the page whose answer it shows: spark 30 (overview), now 15 (sessions), month 60.
inline int default_seconds(const std::string &page) {
  if (page == "overview" || page == "spark" || page == "clock") return 30;
  if (page == "sessions" || page == "now") return 15;
  if (page == "requests") return 10;
  return 60;
}

// A number a flat JSON object gives `key` ({"overview": 30, ...}, as GET /config's page_seconds
// is kept); `fallback` when it has none or the value is not a number.
inline double json_number(const std::string &json, const std::string &key, double fallback) {
  std::string quoted = "\"" + key + "\"";
  size_t at = json.find(quoted);
  if (at == std::string::npos) return fallback;
  size_t colon = json.find(':', at + quoted.size());
  if (colon == std::string::npos) return fallback;
  for (size_t i = at + quoted.size(); i < colon; i++) {
    if (json[i] != ' ' && json[i] != '\t' && json[i] != '\n' && json[i] != '\r') return fallback;
  }
  const char *start = json.c_str() + colon + 1;
  char *end = nullptr;
  double v = std::strtod(start, &end);
  return end == start ? fallback : v;
}

struct Slot {
  int screen;
  std::string page;
  int seconds;   // its page's page_seconds: how often it reads its route while shown
  int show = 0;  // its page's page_show_seconds: how long it shows; 0 follows rotate_seconds
};

// The rotation: each page of `pages_csv` (GET /config's pages, comma-joined) in order, each of
// its screens with the page's cadence (page_seconds_json, else its default, held to the bounds)
// and its show time (page_show_json, held to SHOW_SECONDS_MIN..MAX; none when it has none);
// an id the firmware does not know, or one given twice, is skipped. No page at all (no config
// yet, or none the firmware knows) is every page in the server's default order.
inline std::vector<Slot> rotation_slots(const std::string &pages_csv, const std::string &page_seconds_json,
                                        const std::string &page_show_json = "") {
  std::vector<std::string> pages;
  size_t start = 0;
  while (start <= pages_csv.size()) {
    size_t comma = pages_csv.find(',', start);
    if (comma == std::string::npos) comma = pages_csv.size();
    std::string id = pages_csv.substr(start, comma - start);
    bool seen = false;
    for (const std::string &p : pages) seen = seen || p == id;
    if (!seen && !screens_for(id).empty()) pages.push_back(id);
    start = comma + 1;
  }
  if (pages.empty()) pages.assign(PAGE_IDS, PAGE_IDS + 7);
  std::vector<Slot> slots;
  for (const std::string &p : pages) {
    double s = json_number(page_seconds_json, p, default_seconds(p));
    int secs = s != s ? default_seconds(p) : s < PAGE_SECONDS_MIN ? PAGE_SECONDS_MIN
               : s > PAGE_SECONDS_MAX ? PAGE_SECONDS_MAX : (int)s;
    double v = json_number(page_show_json, p, 0);
    int show = !(v >= SHOW_SECONDS_MIN) ? 0 : v > SHOW_SECONDS_MAX ? SHOW_SECONDS_MAX : (int)v;
    for (int screen : screens_for(p)) slots.push_back({screen, p, secs, show});
  }
  return slots;
}

// `a` is at or past `b` on millis(), which wraps every ~49 days.
inline bool reached(uint32_t a, uint32_t b) { return (int32_t)(a - b) >= 0; }

// How long ago `since` was (ms), at most AGE_MAX_MS: past it `since` is moved up, so an age asked
// for each second never comes round again as millis() wraps, on a page that stays for weeks. Longer
// than any page's show or read time (an hour). A `since` just ahead of `now` is 0.
static const uint32_t AGE_MAX_MS = 7200000;

inline uint32_t age_ms(uint32_t &since, uint32_t now) {
  uint32_t gone = now - since;
  if (gone > UINT32_MAX - 60000u) return 0;
  if (gone > AGE_MAX_MS) {
    since = now - AGE_MAX_MS;
    gone = AGE_MAX_MS;
  }
  return gone;
}

struct Rotation {
  std::vector<Slot> slots;
  size_t index = 0;
  bool started = false;
  uint32_t shown_at = 0;      // millis() the current slot came up
  uint32_t read_at = 0;       // millis() its route was last asked for
  uint32_t held_until = 0;    // a touch holds the page until then
  bool held = false;
  bool paused = false;        // the top bar's pause button: the page stays until it is tapped again
  bool show_countdown = true; // GET /config's show_countdown: the countdown line along the bottom
  int rotate_seconds = 0;     // GET /config's rotate_seconds: 0 stays until a swipe
  bool night_clock = false;   // CLOCK shows alone (night_clock_tick): no turning, no swipe
  bool clock_hours = false;   // the hours it does so in are on (night_clock_at)
  bool night_open = false;    // ... and a tap has the pages open in them
  bool clock_red = false;     // ... in red (night_mode red_clock)
};

inline Rotation &rotation() {
  static Rotation r;
  return r;
}

enum class Step { Stay, Read, Advance };

// rotate_seconds as the rotation uses it: 0 (no automatic rotation) for 0 or less, else held to
// PAGE_SECONDS_MIN..PAGE_SECONDS_MAX.
inline int rotate_seconds_from(double configured) {
  if (!(configured > 0)) return 0;
  return configured < PAGE_SECONDS_MIN ? PAGE_SECONDS_MIN
         : configured > PAGE_SECONDS_MAX ? PAGE_SECONDS_MAX : (int)configured;
}

// What a tick at `now` does: move to the next slot when the current one has a show time (its own,
// else rotate_seconds when set) and has shown that long (and no touch holds it, and no detail is open); else read its route again
// when its page_seconds have passed since the last read; else stay. A touch's hold ends for good
// once its time has passed (cleared here, on the tick that sees it): millis() wraps every ~49 days,
// and a hold left set would read as active again half a wrap later.
inline Step rotation_step(Rotation &r, uint32_t now, bool detail_open) {
  if (r.held && reached(now, r.held_until)) r.held = false;
  if (!r.started || r.slots.empty()) return Step::Stay;
  const Slot &s = r.slots[r.index % r.slots.size()];
  bool held = detail_open || r.held || r.paused;
  int show = s.show > 0 ? s.show : r.rotate_seconds;
  uint32_t shown = age_ms(r.shown_at, now), read = age_ms(r.read_at, now);
  if (show > 0 && !held && r.slots.size() > 1 && shown >= (uint32_t)show * 1000u) return Step::Advance;
  if (read >= (uint32_t)s.seconds * 1000u) return Step::Read;
  return Step::Stay;
}

// Whether what a page does by itself while it shows (TODAY BY's steps through its dimensions) waits:
// for an open detail or pop-up, and the pause button. A touch's hold keeps the page, which goes on.
inline bool steps_held(const Rotation &r, bool detail_open) { return detail_open || r.paused; }

// The pause button: a paused rotation stays on its page; resumed, the page shows its whole time
// again from `now`.
inline void pause_toggle(Rotation &r, uint32_t now) {
  r.paused = !r.paused;
  if (!r.paused) r.shown_at = now;
}

// The countdown line along the bottom (as luxwx's kiosk progress bar), unless the playlist turned it
// off: while the rotation turns (the page has a show time, more than one slot, and no detail or
// pause holds it), how much of the page's time has gone (0..1), how long is left and when it ends. A
// touch's hold past the page's time runs the line on to the hold's end, when the page turns.
struct Countdown {
  bool turning = false;
  double done = 0;
  uint32_t left_ms = 0;
  uint32_t ends_at = 0;  // millis()
};

inline Countdown countdown(const Rotation &r, uint32_t now, bool detail_open) {
  Countdown c;
  if (!r.show_countdown || !r.started || r.slots.size() < 2 || detail_open || r.paused) return c;
  const Slot &s = r.slots[r.index % r.slots.size()];
  int show = s.show > 0 ? s.show : r.rotate_seconds;
  if (show <= 0) return c;
  uint32_t total = (uint32_t)show * 1000u;
  if (r.held && !reached(now, r.held_until) && !reached(r.shown_at + total, r.held_until)) {
    total = r.held_until - r.shown_at;
  }
  uint32_t gone = (uint32_t)(now - r.shown_at);
  if ((int32_t)gone < 0) gone = 0;
  if (gone > total) gone = total;
  c.turning = true;
  c.done = (double)gone / total;
  c.left_ms = total - gone;
  c.ends_at = r.shown_at + total;
  return c;
}

// The page id on `screen` for telemetry's current_page: the current slot's page when the rotation
// shows it; empty on any other screen (setup, a status page) or before the rotation starts.
inline std::string current_page(const Rotation &r, int screen) {
  if (!r.started || r.slots.empty() || !is_usage_screen(screen)) return "";
  const Slot &s = r.slots[r.index % r.slots.size()];
  return s.screen == screen ? s.page : "";
}

// The slot `delta` places from the current one (a swipe: +1 next, -1 previous), wrapping.
inline size_t slot_after(const Rotation &r, int delta) {
  if (r.slots.empty()) return 0;
  long n = (long)r.slots.size();
  long i = ((long)(r.index % r.slots.size()) + delta) % n;
  return (size_t)(i < 0 ? i + n : i);
}

// The shortest horizontal drag (px, on the 1280-wide canvas) read as a swipe.
static const int SWIPE_MIN_PX = 80;

// The rotation step a drag from where the finger went down to where it lifted makes: +1 (the
// next) for a drag left, -1 (the previous) for a drag right, 0 for a touch or a drag that is not
// mostly sideways. Read from the two points alone, so a scroll the drag started or a slow finger
// still swipes.
inline int swipe_delta(int dx, int dy) {
  int ax = std::abs(dx), ay = std::abs(dy);
  if (ax < SWIPE_MIN_PX || ax * 2 < ay * 3) return 0;
  return dx < 0 ? 1 : -1;
}

// The slot showing `screen`, for keeping the place when the slots are rebuilt from a new config;
// 0 when none shows it.
inline size_t slot_of(const std::vector<Slot> &slots, int screen) {
  for (size_t i = 0; i < slots.size(); i++) {
    if (slots[i].screen == screen) return i;
  }
  return 0;
}

// A pop-up (the display panel, WiFi, the recent errors) holds the rotation while it is open; one left
// open with no touch for this long closes, so the pages turn again.
static const uint32_t POPUP_IDLE_MS = 120000;

inline bool popup_idle(bool open, uint32_t inactive_ms) { return open && inactive_ms >= POPUP_IDLE_MS; }

// Whether local `hour` (0-23) is in the night hours: from `start` up to `end`, across midnight when
// start is after end; the same hours mean no night.
inline bool night_at(int hour, int start, int end) {
  if (start < end) return hour >= start && hour < end;
  if (start > end) return hour >= start || hour < end;
  return false;
}

// What the display does in the night hours (GET /config's night_mode): dim (the night level), off
// (the screen dark), clock or red_clock (only the clock, in the theme's colours or in red, at the
// night level). Absent or unknown reads as dim.
enum class NightMode { Dim, Off, Clock, RedClock };

inline NightMode night_mode_from(const std::string &s) {
  if (s == "off") return NightMode::Off;
  if (s == "clock") return NightMode::Clock;
  if (s == "red_clock") return NightMode::RedClock;
  return NightMode::Dim;
}

// Kept in NVS as one byte; any other byte reads as dim.
inline uint8_t night_mode_byte(NightMode m) { return (uint8_t)m; }
inline NightMode night_mode_of(uint8_t b) { return b <= (uint8_t)NightMode::RedClock ? (NightMode)b : NightMode::Dim; }

inline int level_of(int pct) { return pct < 0 ? 0 : pct > 100 ? 100 : pct; }

// Whether the night clock's hours are on: the night hours with night_mode clock or red_clock. In them
// the clock shows alone, at the night level, unless a tap has the pages open (night_clock_tick).
inline bool night_clock_at(int hour, int night_start, int night_end, NightMode mode) {
  return (mode == NightMode::Clock || mode == NightMode::RedClock) && night_at(hour, night_start, night_end);
}

// Where the rotation stands when its slots are rebuilt from a new config (`old`, at `index`, to
// `now`), with `shown` on screen: the slot to be at, and whether to show it. The screen shown keeps its
// place; one no longer listed starts over. The night clock stays on screen, listed or not, and the
// place kept under it is the page the night ends on.
struct RotationPlace {
  size_t index = 0;
  bool show = false;
};

inline RotationPlace rebuilt_place(const std::vector<Slot> &old, size_t index, const std::vector<Slot> &now, int shown,
                                   bool night_clock) {
  if (now.empty()) return {0, true};
  if (night_clock && is_usage_screen(shown)) {
    return {old.empty() ? 0 : slot_of(now, old[index % old.size()].screen), false};
  }
  size_t at = slot_of(now, shown);
  return {at, now[at].screen != shown};
}

// A tap on the night clock opens the pages, at the day level, until no touch has come for
// NIGHT_OPEN_MS; then the clock is back.
static const uint32_t NIGHT_OPEN_MS = 300000;

// Whether the clock shows alone or a tap (night_open set) has the pages open, from the hours
// (clock_hours) and how long ago the last touch was (the display's inactive time): once a second, at
// a tap, and as the hours change. The hours' end closes the opening.
inline void night_clock_tick(Rotation &r, uint32_t inactive_ms) {
  r.night_open = r.night_open && r.clock_hours && inactive_ms < NIGHT_OPEN_MS;
  r.night_clock = r.clock_hours && !r.night_open;
}

// The slot shown as the night clock leaves the screen: the one the rotation was at; for a tap, the
// next that is not CLOCK itself, unless the playlist holds nothing else.
inline size_t night_leave_slot(const Rotation &r) {
  if (r.slots.empty()) return 0;
  size_t n = r.slots.size(), at = r.index % n;
  for (size_t i = 0; r.night_open && i < n; i++) {
    if (r.slots[(at + i) % n].screen != 25) return (at + i) % n;
  }
  return at;
}

// How often the night clock reads the overview, for the spend under the time (ms).
static const uint32_t NIGHT_READ_MS = 300000;

// The backlight percent at local `hour` (0-23): `night` in the night hours (night_at), else `day`;
// 0 in the night hours when night_mode is off. 0 is off: the screen is dark until a touch wakes it.
inline int brightness_at(int hour, int day, int night, int night_start, int night_end, NightMode mode = NightMode::Dim) {
  if (!night_at(hour, night_start, night_end)) return level_of(day);
  return mode == NightMode::Off ? 0 : level_of(night);
}

// A touch on a dark screen lights it for WAKE_MS, at the day level, or at 60% when the day level is
// itself off.
static const uint32_t WAKE_MS = 30000;

inline int wake_level(int day) { return level_of(day) > 0 ? level_of(day) : 60; }

// The woken light's end (millis), once a second: while the screen is being touched (the display's
// inactive time under a second) it runs WAKE_MS from now, so it does not go dark under a hand. An
// end that is past is no wake (0): kept, it would read as ahead again half a wrap of millis() later.
inline uint32_t wake_extend(uint32_t until, uint32_t now, uint32_t inactive_ms) {
  if (until == 0 || reached(now, until)) return 0;
  if (inactive_ms >= 1000) return until;
  uint32_t next = now + WAKE_MS;
  return next == 0 ? 1 : next;
}

// The backlight the display shows: the schedule's level, or, while a touch has woken a dark screen,
// the wake level.
inline int backlight_level(int scheduled, bool woken, int day) {
  return scheduled == 0 && woken ? wake_level(day) : scheduled;
}

}  // namespace luxtokens_ui
