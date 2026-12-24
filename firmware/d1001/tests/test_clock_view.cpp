// clock_view.h: the clock's face in either clock, the date under it, an epoch second as a local date
// and time across zones, month ends, leap days and 1970, and the spend figures. Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>

#include "../common/d1001/clock_view.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(bool ok, const char *what) {
  if (!ok) {
    std::printf("FAIL %s\n", what);
    failures++;
  }
}

static void expect_eq(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

static bool same(const LocalTime &t, int y, int mo, int d, int h, int mi) {
  return t.year == y && t.month == mo && t.day == d && t.hour == h && t.minute == mi;
}

int main() {
  // The face, 12h and 24h.
  ClockFace f = clock_face(21, 5, true, false);
  expect_eq(f.time, "9:05", "9:05 PM: no leading zero");
  expect_eq(f.suffix, "PM", "PM");
  expect_eq(clock_face(0, 0, true, false).time, "12:00", "midnight is 12:00");
  expect_eq(clock_face(0, 0, true, false).suffix, "AM", "midnight is AM");
  expect_eq(clock_face(12, 30, true, false).suffix, "PM", "noon is PM");
  expect_eq(clock_face(21, 5, false, false).time, "21:05", "24h");
  expect_eq(clock_face(21, 5, false, false).suffix, "", "24h has no suffix");
  expect_eq(clock_face(7, 9, false, false).time, "07:09", "24h keeps its leading zero");
  // The flip clock's face: two digits of hours in either clock, so no card is missing.
  expect_eq(clock_face(3, 24, true, true).time, "03:24", "flip clock, 3:24 AM");
  expect_eq(clock_face(3, 24, true, true).suffix, "AM", "flip clock, AM");
  expect_eq(clock_face(13, 0, true, true).time, "01:00", "flip clock, 1 PM");
  expect_eq(clock_face(0, 5, true, true).time, "12:05", "flip clock, past midnight");
  expect_eq(clock_face(7, 9, false, true).time, "07:09", "flip clock, 24h");
  for (int h = 0; h < 24; h++) {
    ClockPlaces c = clock_places(clock_face(h, 0, true, true).time);
    expect(!c.text[0].empty(), "flip clock: the tens of hours' card stands at every hour");
  }
  expect_eq(clock_face(25, 61, false, false).time, "01:01", "an hour or minute past its range wraps");

  // The digits centred over the date: the AM or PM is balanced while the hour is one digit.
  expect_eq(clock_balance(clock_face(3, 18, true, false)), "AM", "3:18 AM is balanced");
  expect_eq(clock_balance(clock_face(21, 59, true, false)), "PM", "9:59 PM is balanced");
  expect_eq(clock_balance(clock_face(22, 0, true, false)), "", "10:00 PM fills the width");
  expect_eq(clock_balance(clock_face(3, 18, true, true)), "", "03:18 AM on the flip clock fills the width");
  expect_eq(clock_balance(clock_face(3, 18, false, false)), "", "24h has nothing to balance");

  // The date line.
  expect_eq(date_line(2026, 12, 8), "Tuesday, December 8", "2026-12-08 is a Tuesday");
  expect_eq(date_line(2024, 2, 29), "Thursday, February 29", "a leap day");
  expect_eq(date_line(2000, 1, 1), "Saturday, January 1", "2000-01-01");
  expect_eq(date_line(2026, 13, 1), "", "a month past 12 is no date");
  expect_eq(date_line(2026, 1, 0), "", "day 0 is no date");

  // An epoch second as a local date and time.
  const long long at = 1796767140LL;  // 2026-12-08 21:59 UTC
  expect(same(local_time(at, 0), 2026, 12, 8, 21, 59), "UTC");
  expect(same(local_time(at, -360), 2026, 12, 8, 15, 59), "Chicago, six hours west");
  expect(same(local_time(at, 180), 2026, 12, 9, 0, 59), "three hours east crosses into the next day");
  expect(same(local_time(1772323200LL, 0), 2026, 3, 1, 0, 0), "2026-03-01 after a non-leap February");
  expect(same(local_time(1709164800LL, 0), 2024, 2, 29, 0, 0), "2024-02-29");
  expect(same(local_time(0, 0), 1970, 1, 1, 0, 0), "the epoch");
  expect(same(local_time(0, -60), 1969, 12, 31, 23, 0), "before the epoch");
  expect(same(local_time(1798761599LL, 0), 2026, 12, 31, 23, 59), "the year's last minute");

  // The time split into its places, each its own label, so a minute redraws only the digits it
  // changes.
  ClockPlaces p = clock_places("9:05");
  expect_eq(p.text[0], "", "9:05: no tens of hours");
  expect_eq(p.text[1], "9", "9:05: the hour");
  expect_eq(p.text[2], ":", "9:05: the colon");
  expect_eq(p.text[3], "0", "9:05: tens of minutes");
  expect_eq(p.text[4], "5", "9:05: the minute");
  p = clock_places("21:05");
  expect_eq(p.text[0] + p.text[1] + p.text[2] + p.text[3] + p.text[4], "21:05", "21:05 whole");
  expect_eq(p.text[0], "2", "21:05: tens of hours");
  p = clock_places(UNKNOWN);
  expect_eq(p.text[1], UNKNOWN, "no time: the unknown mark in the hour's place");
  expect_eq(p.text[0] + p.text[2] + p.text[3] + p.text[4], "", "no time: the other places empty");
  p = clock_places("");
  expect_eq(p.text[0] + p.text[1] + p.text[2] + p.text[3] + p.text[4], "", "an empty time: every place empty");

  // The spend under the time.
  expect_eq(clock_spend(659.02), "$659.02", "today's spend");
  expect_eq(clock_spend(std::nan("")), UNKNOWN, "an unknown spend");

  // The flip clock: off until the config turns it on; a digit that changes to another flips.
  expect(!clock_flip(), "the flip clock is off by default");
  expect(flips("1", "2"), "a digit to another flips");
  expect(flips("9", "0"), "9 to 0 flips");
  expect(!flips("4", "4"), "the same digit does not flip");
  expect(!flips("", "1"), "a place that fills is set, not flipped");
  expect(!flips("1", ""), "a place that empties is set, not flipped");
  expect(!flips(UNKNOWN, "5"), "the unknown mark is set, not flipped");

  // Where a flip stands on a card 500 px tall: the old top half falls to the split, then the new
  // bottom half falls from it to the foot.
  FlipEdges e = flip_edges(0, 500);
  expect(e.top == 0 && e.bottom == 250, "a flip starts with the old digit whole");
  e = flip_edges(250, 500);
  expect(e.top > 0 && e.top < 125 && e.bottom == 250, "the top half falls, speeding up (a quarter in, under half way)");
  e = flip_edges(500, 500);
  expect(e.top == 250 && e.bottom == 250, "half way: the old top half is down, its bottom half still shows");
  e = flip_edges(750, 500);
  expect(e.top == 250 && e.bottom > 375 && e.bottom < 500, "the bottom half falls, slowing (three quarters in, past half way)");
  e = flip_edges(1000, 500);
  expect(e.top == 250 && e.bottom == 500, "a flip ends with the new digit whole");
  e = flip_edges(1400, 500);
  expect(e.top == 250 && e.bottom == 500, "past its end, the flip stays ended");
  int32_t last_top = -1, last_bottom = -1;
  bool steady = true;
  for (int32_t p = 0; p <= 1000; p += 10) {
    FlipEdges f = flip_edges(p, 501);
    if (f.top < last_top || f.bottom < last_bottom || f.top > 250 || f.bottom > 501) steady = false;
    last_top = f.top;
    last_bottom = f.bottom;
  }
  expect(steady, "the edges only move down, within the card (an odd height too)");

  // The face as wide with the cards as without: the colon gives up the four gaps.
  expect(flip_colon_width(228) + 4 * FLIP_GAP == 228, "the colon gives up the gaps between the cards");
  // A card a little lighter than the panel, towards the text.
  uint32_t card = flip_card_colour(0x141920, 0xe6e9ee);
  expect(card != 0x141920 && ((card >> 16) & 0xff) > 0x14 && ((card >> 16) & 0xff) < 0x40,
         "a card stands a little off the panel, towards the text");

  if (failures) {
    std::printf("test_clock_view: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("test_clock_view: ok\n");
  return 0;
}
