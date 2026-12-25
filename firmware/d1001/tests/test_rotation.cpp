// rotation.h: the usage pages' rotation from GET /config's pages and page_seconds, the tick, the
// swipe, and the backlight by time of day. Run with `make unit`.
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/rotation.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect_n(long long got, long long want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %lld, want %lld\n", what, got, want);
    failures++;
  }
}

static std::string screens(const std::vector<Slot> &slots) {
  std::string s;
  for (const Slot &x : slots) s += std::to_string(x.screen) + ":" + std::to_string(x.seconds) + " ";
  return s;
}

static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

int main() {
  // The config's order and seconds; each page's screens in turn.
  auto slots = rotation_slots("sessions,overview,today", R"({"sessions": 20, "overview": 45})");
  expect(screens(slots), "13:20 12:45 15:60 16:60 ", "config order, its seconds, defaults for the rest");
  expect(slots[0].page, "sessions", "slot page");
  // No config yet: every page in the server's default order with the documented defaults.
  expect(screens(rotation_slots("", "")), "12:30 13:15 14:10 15:60 16:60 17:60 18:60 19:60 20:60 24:60 ", "default rotation");
  expect(screens(rotation_slots("trends", "")), "19:60 20:60 24:60 ", "trends: the chart, the hour heatmap, the calendar");
  // Every page id at once has a page dot for each of its screens.
  expect_n(rotation_slots("overview,sessions,requests,today,breakdown,hosts,trends,spark,now,month", "").size() <=
               (size_t)DOTS_MAX, 1, "every page's screens have a dot");
  // The big cards: each its own page, with its own cadence.
  expect(screens(rotation_slots("spark,now,month", "")), "21:30 22:15 23:60 ", "the big cards");
  expect(screens(rotation_slots("month,overview", R"({"month": 300})")), "23:300 12:30 ",
         "a big card among the pages, at its page_seconds");
  // Unknown ids and repeats are skipped; nothing known is the default.
  expect(screens(rotation_slots("weather,hosts,hosts", "")), "18:60 ", "unknown and repeated ids skipped");
  expect(screens(rotation_slots("weather", "")), screens(rotation_slots("", "")), "nothing known: default");
  // Seconds held to 5..3600; a value that is not a number is the default.
  expect(screens(rotation_slots("requests,hosts,sessions", R"({"requests": 1, "hosts": 99999, "sessions": "x"})")),
         "14:5 18:3600 13:15 ", "seconds held to their bounds");
  // A key must be the whole key: "overview" does not read "overview_x".
  expect_n((long long)json_number(R"({"overview_x": 7, "overview": 40})", "overview", 0), 40, "exact key");
  expect_n((long long)json_number(R"({"a": 1})", "b", 9), 9, "missing key");

  // rotate_seconds 0: a page stays until a swipe, reading every page_seconds.
  Rotation r;
  r.slots = rotation_slots("sessions,requests", "");
  r.started = true;
  r.shown_at = 1000;
  r.read_at = 1000;
  expect_n((int)rotation_step(r, 15999, false), (int)Step::Stay, "before its page_seconds");
  expect_n((int)rotation_step(r, 16000, false), (int)Step::Read, "page_seconds up: it reads again");
  expect_n((int)rotation_step(r, 999000, false), (int)Step::Read, "no rotate_seconds: it never moves on");

  // rotate_seconds 40: it moves on after 40 s; reads every 15 s (sessions' cadence) meanwhile.
  r.rotate_seconds = 40;
  expect_n((int)rotation_step(r, 16000, false), (int)Step::Read, "reads on its cadence");
  r.read_at = 40000;
  expect_n((int)rotation_step(r, 40999, false), (int)Step::Stay, "before rotate_seconds");
  expect_n((int)rotation_step(r, 41000, false), (int)Step::Advance, "rotate_seconds up");
  expect_n((int)rotation_step(r, 41000, true), (int)Step::Stay, "an open detail holds it");
  expect_n((int)rotation_step(r, 55000, true), (int)Step::Read, "held, it still reads on its cadence");
  r.held = true;
  r.held_until = 61000;
  expect_n((int)rotation_step(r, 45000, false), (int)Step::Stay, "a touch holds it");
  expect_n((int)rotation_step(r, 61000, false), (int)Step::Advance, "the hold ends");
  // millis() wraps: a slot shown just before the wrap still moves on after rotate_seconds.
  Rotation w = r;
  w.held = false;
  w.shown_at = 0xFFFFF000u;
  w.read_at = 0xFFFFF000u;
  expect_n((int)rotation_step(w, 0x00001000u, false), (int)Step::Stay, "8 s across the wrap");
  expect_n((int)rotation_step(w, 0x00009000u, false), (int)Step::Advance, "40 s across the wrap");
  expect_n(rotate_seconds_from(0), 0, "0 is no rotation");
  expect_n(rotate_seconds_from(-3), 0, "below 0 is no rotation");
  expect_n(rotate_seconds_from(2), 5, "held to 5");
  expect_n(rotate_seconds_from(99999), 3600, "held to 3600");
  // One slot never advances; it reads again.
  Rotation one;
  one.slots = rotation_slots("hosts", "");
  one.started = true;
  expect_n((int)rotation_step(one, 60000, false), (int)Step::Read, "a single page reads again");
  Rotation idle;
  expect_n((int)rotation_step(idle, 99999, false), (int)Step::Stay, "not started");

  // page_show_seconds: a page with its own show time moves on after it, whatever rotate_seconds;
  // one without follows rotate_seconds (0: until a swipe). Each of a page's screens shows it.
  Rotation sh;
  sh.slots = rotation_slots("today,hosts,trends", "", "{\"today\":20,\"trends\":99999,\"hosts\":0}");
  expect_n(sh.slots[0].show, 20, "today's own show time");
  expect_n(sh.slots[1].show, 20, "on each of today's screens");
  expect_n(sh.slots[2].show, 0, "hosts: 0 is no show time of its own");
  expect_n(sh.slots[3].show, 3600, "held to 3600");
  sh.started = true;
  sh.rotate_seconds = 0;
  sh.index = 0;
  sh.shown_at = 0;
  sh.read_at = 0;
  expect_n((int)rotation_step(sh, 19999, false), (int)Step::Stay, "before its show time");
  expect_n((int)rotation_step(sh, 20000, false), (int)Step::Advance, "its show time, rotate_seconds 0");
  expect_n((int)rotation_step(sh, 20000, true), (int)Step::Stay, "a detail holds it");
  sh.index = 2;
  expect_n((int)rotation_step(sh, 999000, false), (int)Step::Read, "hosts: no show time, rotate 0 stays");
  sh.rotate_seconds = 40;
  expect_n((int)rotation_step(sh, 41000, false), (int)Step::Advance, "hosts follows rotate_seconds");
  sh.index = 0;
  expect_n((int)rotation_step(sh, 20000, false), (int)Step::Advance, "today's own time over rotate_seconds");
  expect_n(rotation_slots("hosts", "", "{\"hosts\":\"20\"}")[0].show, 0, "a non-number is none");
  expect_n(rotation_slots("hosts", "", "{\"hosts\":-5}")[0].show, 0, "below 1 is none");
  expect_n(rotation_slots("hosts", "", "null")[0].show, 0, "no object");
  expect_n(rotation_slots("hosts", "")[0].show, 0, "an old config");

  // current_page: the current slot's page on its own screen, else nothing.
  Rotation cp;
  cp.slots = rotation_slots("today,hosts", "");
  expect(current_page(cp, 15), "", "not started");
  cp.started = true;
  cp.index = 1;
  expect(current_page(cp, 16), "today", "today's second screen");
  expect(current_page(cp, 18), "", "a screen the current slot is not on");
  expect(current_page(cp, 1), "", "setup is no page");
  cp.index = 2;
  expect(current_page(cp, 18), "hosts", "hosts");

  // Swipes wrap both ways.
  r.index = 0;
  expect_n((long long)slot_after(r, -1), 1, "previous wraps to the last");
  expect_n((long long)slot_after(r, 1), 1, "next");
  r.index = 1;
  expect_n((long long)slot_after(r, 1), 0, "next wraps to the first");
  expect_n((long long)slot_of(rotation_slots("", ""), 17), 5, "a screen's slot");
  expect_n((long long)slot_of(rotation_slots("hosts", ""), 17), 0, "a screen no longer shown: the first");

  // A swipe is read from where the finger went down to where it lifted: left the next, right the
  // previous, whatever scrolled or how fast it moved.
  expect_n(swipe_delta(-300, 20), 1, "a leftward drag: the next");
  expect_n(swipe_delta(300, -20), -1, "a rightward drag: the previous");
  expect_n(swipe_delta(-SWIPE_MIN_PX, 0), 1, "the shortest swipe");
  expect_n(swipe_delta(-(SWIPE_MIN_PX - 1), 0), 0, "shorter is a touch");
  expect_n(swipe_delta(5, 3), 0, "a tap");
  expect_n(swipe_delta(-200, 180), 0, "a diagonal drag is no swipe");
  expect_n(swipe_delta(40, -400), 0, "an upward drag is no swipe");

  expect_n(is_usage_screen(12), 1, "the header (overview) is a usage screen");
  expect_n(is_usage_screen(0), 0, "screen 0 is no usage screen");
  expect_n(is_usage_screen(18), 1, "hosts is a usage screen");
  expect_n(is_usage_screen(20), 1, "when is a usage screen");
  expect_n(is_usage_screen(21), 1, "spark is a usage screen");
  expect_n(is_usage_screen(23), 1, "month is a usage screen");
  expect_n(is_usage_screen(24), 1, "days is a usage screen");
  expect_n(is_usage_screen(27), 0, "past the last (insights, 26) is not");
  expect_n(is_usage_screen(3), 0, "claim is not");

  // Pause: the page stays however long it shows, and resumed it shows its whole time again.
  {
    Rotation p;
    p.slots = rotation_slots("sessions,requests", "");
    p.started = true;
    p.rotate_seconds = 40;
    p.shown_at = 0;
    p.read_at = 0;
    pause_toggle(p, 1000);
    expect_n(p.paused, 1, "paused");
    expect_n((int)rotation_step(p, 90000, false) == (int)Step::Advance, 0, "paused: never moves on");
    expect_n(countdown(p, 20000, false).turning, 0, "paused: no countdown");
    pause_toggle(p, 100000);
    expect_n(p.paused, 0, "resumed");
    expect_n((int)rotation_step(p, 139999, false) == (int)Step::Advance, 0, "resumed: its whole time again");
    expect_n((int)rotation_step(p, 140000, false), (int)Step::Advance, "then moves on");

    Rotation c;
    c.slots = rotation_slots("sessions,requests", "");
    c.started = true;
    c.rotate_seconds = 40;
    c.shown_at = 10000;
    Countdown half = countdown(c, 30000, false);
    expect_n(half.turning, 1, "a turning rotation counts down");
    expect_n((long long)(half.done * 100 + 0.5), 50, "half its time gone");
    expect_n(half.left_ms, 20000, "half its time left");
    expect_n(countdown(c, 30000, true).turning, 0, "an open detail stops it");
    // A touch holds the page past its time: the line runs on to when the hold ends.
    c.held = true;
    c.held_until = 90000;
    Countdown held = countdown(c, 30000, false);
    expect_n(held.turning, 1, "held by a touch, the line still moves");
    expect_n((long long)(held.done * 100 + 0.5), 25, "over the whole time the page stays");
    expect_n(held.left_ms, 60000, "until the hold ends");
    expect_n(held.ends_at, 90000, "when the page turns");
    expect_n((int)rotation_step(c, 89999, false) == (int)Step::Advance, 0, "and not before the page turns");
    c.held_until = 40000;
    expect_n(countdown(c, 30000, false).left_ms, 20000, "a hold inside its time changes nothing");
    // What a page does by itself (TODAY BY's steps) goes on under a touch's hold.
    expect_n(steps_held(c, false), 0, "a touch's hold does not stop the steps");
    expect_n(steps_held(c, true), 1, "an open detail does");
    c.paused = true;
    expect_n(steps_held(c, false), 1, "the pause button does");
    c.paused = false;
    c.held = false;
    c.show_countdown = false;
    expect_n(countdown(c, 30000, false).turning, 0, "the playlist turned it off");
    c.show_countdown = true;
    c.rotate_seconds = 0;
    expect_n(countdown(c, 30000, false).turning, 0, "no show time: no countdown");
    Rotation one;
    one.slots = rotation_slots("hosts", "");
    one.started = true;
    one.rotate_seconds = 40;
    expect_n(countdown(one, 1000, false).turning, 0, "one slot: nothing to count down to");
  }

  // Brightness: night across midnight, a same-hour schedule never night.
  expect_n(brightness_at(23, 80, 20, 22, 7), 20, "night after its start");
  expect_n(brightness_at(6, 80, 20, 22, 7), 20, "night before its end");
  expect_n(brightness_at(7, 80, 20, 22, 7), 80, "day from the end hour");
  expect_n(brightness_at(13, 80, 20, 9, 17), 20, "a daytime night window");
  expect_n(brightness_at(3, 80, 20, 7, 7), 80, "no night when start equals end");
  // 0 is off, and a low level is the level asked for.
  expect_n(brightness_at(23, 80, 0, 22, 7), 0, "a night level of 0 is off");
  expect_n(brightness_at(12, 0, 20, 22, 7), 0, "a day level of 0 is off");
  expect_n(brightness_at(3, 0, 0, 22, 7), 0, "both 0: off all the time");
  expect_n(brightness_at(23, 80, 3, 22, 7), 3, "a night level of 3 is 3");
  expect_n(brightness_at(23, 80, 250, 22, 7), 100, "past 100 is 100");
  expect_n(brightness_at(12, -4, 20, 22, 7), 0, "below 0 is off");
  // night_mode: off darkens the night hours whatever their level; the clocks keep the night level.
  expect_n(brightness_at(23, 80, 20, 22, 7, NightMode::Off), 0, "night off: dark at night");
  expect_n(brightness_at(12, 80, 20, 22, 7, NightMode::Off), 80, "night off: the day level by day");
  expect_n(brightness_at(23, 80, 20, 22, 7, NightMode::Clock), 20, "the clock at the night level");
  expect_n(brightness_at(23, 80, 20, 22, 7, NightMode::RedClock), 20, "the red clock at the night level");
  expect_n((int)night_mode_from("off"), (int)NightMode::Off, "night_mode off");
  expect_n((int)night_mode_from("red_clock"), (int)NightMode::RedClock, "night_mode red_clock");
  expect_n((int)night_mode_from(""), (int)NightMode::Dim, "no night_mode is dim");
  expect_n((int)night_mode_from("strobe"), (int)NightMode::Dim, "an unknown night_mode is dim");
  expect_n((int)night_mode_of(night_mode_byte(NightMode::Clock)), (int)NightMode::Clock, "night_mode kept as a byte");
  expect_n((int)night_mode_of(200), (int)NightMode::Dim, "an unknown byte is dim");
  // A touch on a dark screen lights it at the day level, or 60% when the day is off too.
  expect_n(backlight_level(0, true, 80), 80, "woken: the day level");
  expect_n(backlight_level(0, true, 0), 60, "woken with the day off: 60%");
  expect_n(backlight_level(0, false, 80), 0, "not woken: dark");
  expect_n(backlight_level(20, true, 80), 20, "a lit screen keeps its level when touched");
  // The night clock: the night hours with night_mode clock or red_clock.
  expect_n(night_clock_at(23, 22, 7, NightMode::Clock), 1, "clock at night");
  expect_n(night_clock_at(23, 22, 7, NightMode::RedClock), 1, "red clock at night");
  expect_n(night_clock_at(12, 22, 7, NightMode::Clock), 0, "no night clock by day");
  expect_n(night_clock_at(23, 22, 7, NightMode::Dim), 0, "dim: no night clock");
  expect_n(night_clock_at(23, 22, 7, NightMode::Off), 0, "off: no night clock");
  expect_n(night_clock_at(3, 5, 5, NightMode::Clock), 0, "no night hours: no night clock");
  // A tap opens the pages over the night clock until no touch has come for NIGHT_OPEN_MS.
  {
    Rotation r;
    r.clock_hours = true;
    night_clock_tick(r, 0);
    expect_n(r.night_clock && !r.night_open, 1, "the clock's hours: the clock");
    r.night_open = true;
    night_clock_tick(r, NIGHT_OPEN_MS - 1);
    expect_n(!r.night_clock && r.night_open, 1, "a tap: the pages");
    night_clock_tick(r, NIGHT_OPEN_MS);
    expect_n(r.night_clock && !r.night_open, 1, "five minutes with no touch: the clock");
    night_clock_tick(r, 0);
    expect_n(r.night_clock, 1, "only a tap opens them again");
    r.night_open = true;
    r.clock_hours = false;
    night_clock_tick(r, 0);
    expect_n(r.night_clock || r.night_open, 0, "past the hours: neither");
  }
  // CLOCK as a page id.
  expect_n(screens_for("clock").size() == 1 && screens_for("clock")[0] == 25, 1, "clock is screen 25");
  expect_n(is_usage_screen(25), 1, "the clock is a usage screen");
  // INSIGHTS as a page id, the last usage screen.
  expect_n(screens_for("insights").size() == 1 && screens_for("insights")[0] == 26, 1, "insights is screen 26");
  expect_n(is_usage_screen(26), 1, "insights is a usage screen");
  expect_n(is_usage_screen(27), 0, "past insights is not");
  expect_n(default_seconds("insights"), 60, "insights reads every 60 s, as the server's page_seconds says");
  expect_n(default_seconds("clock"), 30, "the clock reads as often as the overview");
  // The woken light runs 30 s from the last touch.
  expect_n(wake_extend(31000, 20000, 200), 20000 + WAKE_MS, "touched while woken: 30 s from now");
  expect_n(wake_extend(31000, 20000, 5000), 31000, "not touched: the end stays");
  expect_n(wake_extend(31000, 32000, 0), 0, "past its end: no new light, and no wake kept");
  // An end kept would read as ahead again half a wrap of millis() on.
  expect_n(wake_extend(wake_extend(31000, 32000, 5000), 31000u + 0x80000000u + 1u, 5000), 0, "25 days on: still no wake");
  expect_n(wake_extend(0, 20000, 0), 0, "never woken: nothing");

  // A page that stays for weeks (one page, paused, or no rotation) then turns and reads as any other.
  {
    Rotation r;
    r.slots = rotation_slots("overview", "", "");
    r.started = true;
    r.rotate_seconds = 30;
    const uint32_t HOUR = 3600000u;
    uint32_t now = 1000;
    r.shown_at = r.read_at = now;
    int reads = 0;
    for (int h = 0; h < 24 * 60; h++) {  // 60 days: past millis()'s half wrap and its wrap
      now += HOUR;
      Step s = rotation_step(r, now, false);
      if (s == Step::Read) {
        reads++;
        r.read_at = now;
      }
      if (h == 24 * 26 || h == 24 * 55) {
        std::vector<Slot> one = r.slots;
        r.slots = rotation_slots("overview,sessions", "", "");
        expect_n((int)rotation_step(r, now, false), (int)Step::Advance, "a page added after weeks on one: it turns");
        r.slots = one;
      }
    }
    expect_n(reads, 24 * 60, "one page for 60 days: every read made");
  }

  // A config read rebuilds the slots: the page shown keeps its place, one no longer listed starts
  // over, and the night clock stays, its place kept under it.
  {
    auto a = rotation_slots("overview,sessions,requests,hosts", "", ""), b = rotation_slots("requests,overview", "", "");
    RotationPlace p = rebuilt_place(a, 2, b, 14, false);
    expect_n((int)p.index * 10 + p.show, 0, "the page shown keeps its place in the new order");
    p = rebuilt_place(a, 1, b, 13, false);
    expect_n((int)p.index * 10 + p.show, 1, "a page no longer listed: the first shows");
    p = rebuilt_place(a, 3, a, 25, true);
    expect_n((int)p.index * 10 + p.show, 30, "the night clock, not listed: stays, on HOSTS' place");
    auto c = rotation_slots("overview,clock,hosts", "", "");
    p = rebuilt_place(c, 2, c, 25, true);
    expect_n((int)p.index * 10 + p.show, 20, "the night clock, listed: the place under it kept all the same");
    p = rebuilt_place(a, 3, a, 10, true);
    expect_n(p.show, 1, "a status page at night: a page shows, and the tick puts the clock on it");
  }

  // A pop-up left open with no touch for 2 minutes closes, so the pages turn again.
  expect_n(popup_idle(true, POPUP_IDLE_MS - 1), 0, "a pop-up touched within 2 minutes stays");
  expect_n(popup_idle(true, POPUP_IDLE_MS), 1, "a pop-up left 2 minutes closes");
  expect_n(popup_idle(false, POPUP_IDLE_MS * 10), 0, "no pop-up, nothing to close");

  if (failures) {
    std::printf("test_rotation: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("rotation: all passed\n");
  return 0;
}
