// Adversarial round on the D1001 usage pages (LUXTOKENS-58): hostile server answers, hostile
// telemetry names and the device's own clock, each reproduced against the pure logic in
// common/d1001/*.h. Every FAIL below is a confirmed defect for the author to fix; the CONTROL
// expectations pass today and show the harness sees what it checks. Run with `make unit`.
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/host_view.h"
#include "../common/d1001/rotation.h"
#include "../common/d1001/sessions_view.h"
#include "../common/d1001/trends_view.h"
#include "../common/d1001/usage_format.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(bool ok, const char *what, const std::string &detail) {
  if (!ok) {
    std::printf("FAIL %s: %s\n", what, detail.c_str());
    failures++;
  }
}

// Whether `s` is well-formed UTF-8 (no lead byte without its continuation bytes).
static bool valid_utf8(const std::string &s) {
  size_t i = 0;
  while (i < s.size()) {
    unsigned char c = (unsigned char)s[i];
    size_t n = c < 0x80 ? 1 : (c & 0xE0) == 0xC0 ? 2 : (c & 0xF0) == 0xE0 ? 3 : (c & 0xF8) == 0xF0 ? 4 : 0;
    if (n == 0 || i + n > s.size()) return false;
    for (size_t k = 1; k < n; k++) {
      if (((unsigned char)s[i + k] & 0xC0) != 0x80) return false;
    }
    i += n;
  }
  return true;
}

// CONTROL: the harness itself; clip keeps UTF-8 whole and recolor_safe strips '#'.
static void control() {
  expect(valid_utf8(clip("aaa\xE2\x82\xAC" "bbbb", 5)), "control clip keeps UTF-8 whole", clip("aaa\xE2\x82\xAC" "bbbb", 5));
  expect(!valid_utf8("aaa\xE2"), "control validator sees a split character", "");
  expect(coloured(0xffffff, "a#FF0000 b#").find("#FF0000") == std::string::npos, "control recolor_safe", "");
  std::vector<TrendDay> days = {{"2026-12-03", 1.0, true}, {"2026-12-04", 2.0, true}};
  int weeks = 0;
  auto cells = calendar_cells(days, &weeks);
  expect(weeks == CALENDAR_WEEKS && cells.size() < 7u * 54, "control calendar of two days",
         std::to_string(cells.size()) + " cells, " + std::to_string(weeks) + " weeks");
}

// (1) fetch_trends.yaml keeps calendar.days[].date as the server sent it (only the count is capped
// at CALENDAR_DAYS_MAX); calendar_cells pads from `start` up to the FIRST day, where start is 53
// weeks before the LAST day. A first day after the last makes the padding run across the whole
// gap: two days, ~3.65 million cells (~44 MB), on every paint of WHEN (paint_trends.yaml calls it
// even when the calendar is empty).
static void test_calendar_cells_reversed_dates_unbounded() {
  std::vector<TrendDay> days = {{"9999-12-31", 1.0, true}, {"0001-01-01", 1.0, true}};
  int weeks = 0;
  auto cells = calendar_cells(days, &weeks);
  size_t bound = CALENDAR_DAYS_MAX + 7 * (CALENDAR_WEEKS + 1);
  expect(cells.size() <= bound, "test_calendar_cells_reversed_dates_unbounded",
         std::to_string(cells.size()) + " cells (" + std::to_string(cells.size() * sizeof(CalendarCell) / 1000000) +
             " MB) from a 2-day answer, bound " + std::to_string(bound));
}

// (2) calendar_months walks every day from start to the last day and does a linear std::find over
// every month seen so far: a 2-day answer spanning centuries is O(days x months). 500 years here;
// the server can send 0001-01-01 .. 9999-12-31 (~400x the work) and hold the main loop past the
// watchdog. Only 14 month labels are ever drawn.
static void test_calendar_months_hostile_span() {
  std::vector<TrendDay> days = {{"0001-01-01", 1.0, true}, {"0500-12-31", 1.0, true}};
  auto t0 = std::chrono::steady_clock::now();
  auto months = calendar_months(days);
  double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
  expect(months.size() <= 14, "test_calendar_months_hostile_span",
         std::to_string(months.size()) + " month labels for a 2-day answer, " + std::to_string((int)ms) +
             " ms on the build host");
  int weeks = 0;
  auto cells = calendar_cells(days, &weeks);
  expect(weeks <= CALENDAR_WEEKS + 7, "test_calendar_weeks_hostile_span", std::to_string(weeks) + " week columns");
}

// (3) rotation.h: a swipe sets held = true and held_until = millis() + TOUCH_HOLD_MS, and nothing
// ever clears `held`. reached() compares as int32, so once millis() is 2^31 ms (~24.8 days) past
// held_until the hold reads as "not yet reached" again and the rotation stops advancing for the
// next ~24.8 days, then resumes, cyclically.
static void test_rotation_hold_revives_after_wrap() {
  Rotation r;
  r.slots = rotation_slots("overview,sessions", "{}");
  r.started = true;
  r.rotate_seconds = 30;
  r.held = true;
  r.held_until = 1000 + TOUCH_HOLD_MS;  // one swipe at t = 1 s
  // Control: a minute after the hold expired, the page moves on.
  uint32_t soon = r.held_until + 60000;
  r.shown_at = soon - 31000;
  r.read_at = soon;
  expect(rotation_step(r, soon, false) == Step::Advance, "control rotation advances after the hold", "");
  // ~24.9 days later, with no touch since: still due to advance.
  uint32_t later = r.held_until + 0x80000000u + 5000u;
  r.shown_at = later - 31000;
  r.read_at = later;
  Step got = rotation_step(r, later, false);
  expect(got == Step::Advance, "test_rotation_hold_revives_after_wrap",
         std::string("step ") + (got == Step::Stay ? "Stay" : got == Step::Read ? "Read" : "Advance") +
             " 24.9 days after the only swipe; the expired hold is back on");
}

// (4) sessions_view.h active_rows: the SESSION column is session_id.substr(0, 4) + "…", a byte cut.
// session.id is telemetry any Claude Code user sets; a multi-byte character across byte 4 leaves a
// lead byte without its continuation in the LVGL label.
static void test_session_id_cut_splits_utf8() {
  Session s;
  s.session_id = "abc\xE2\x82\xAC-rest";  // "abc€-rest"
  auto rows = active_rows({s}, 0, 0, 20);
  expect(!rows.empty() && valid_utf8(rows[0].id), "test_session_id_cut_splits_utf8",
         rows.empty() ? "no rows" : "SESSION cell bytes are not valid UTF-8 (lead 0xE2 then \"…\")");
}

// (5) host_view.h: hidden hosts are kept in NVS comma-joined, and host.name is telemetry any user
// sets. A hidden host whose name holds a comma does not survive the round trip (after a reboot it
// shows again, and two other names are hidden instead).
static void test_hidden_hosts_comma_round_trip() {
  std::vector<std::string> hidden = {"build,box"};
  auto back = hidden_from_csv(hidden_csv(hidden));
  expect(back == hidden, "test_hidden_hosts_comma_round_trip",
         std::to_string(back.size()) + " names back from 1 ('" + hidden_csv(hidden) + "')");
}

// (6) usage_format.h clip: "at most `bytes` bytes" is not kept for a budget under 3 bytes; the
// ellipsis alone is 3 bytes (no caller passes < 10 today).
static void test_clip_budget() {
  std::string got = clip("abcdef", 2);
  expect(got.size() <= 2, "test_clip_budget", std::to_string(got.size()) + " bytes for a 2-byte budget");
}

int main() {
  control();
  test_calendar_cells_reversed_dates_unbounded();
  test_calendar_months_hostile_span();
  test_rotation_hold_revives_after_wrap();
  test_session_id_cut_splits_utf8();
  test_hidden_hosts_comma_round_trip();
  test_clip_budget();
  if (failures) {
    std::printf("test_adversarial_round: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("adversarial_round: all passed\n");
  return 0;
}
