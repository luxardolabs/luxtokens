// CLOCK (page id `clock`, screen 25, page_clock.yaml): the time large, the date under it, and today's
// and this month's spend from the overview read. Shown as a playlist's page, and on its own in the
// night hours when night_mode is clock or red_clock (rotation.h night_clock_at); red_clock draws it
// all in one dim red on black, as a bedside clock. Plain C++, checked by tests/test_clock_view.cpp.
#pragma once

#include <cstdint>
#include <cstdio>
#include <string>

#include "usage_format.h"

namespace luxtokens_ui {

// The night clock's red: the time, and the rest dimmer, on black.
static const uint32_t CLOCK_RED = 0xc0281e;
static const uint32_t CLOCK_RED_DIM = 0x7a1a14;
static const uint32_t CLOCK_BLACK = 0x000000;

// The time as the clock draws it: "9:05" and "PM" (12h), or "21:05" and "" (24h). The flip clock's
// (`cards`) hour always has two digits, "09:05", so all four of its cards stand and fill the face.
struct ClockFace {
  std::string time;
  std::string suffix;
};

inline ClockFace clock_face(int hour, int minute, bool twelve, bool cards) {
  hour = ((hour % 24) + 24) % 24;
  minute = ((minute % 60) + 60) % 60;
  char buf[8];
  ClockFace f;
  if (twelve) {
    snprintf(buf, sizeof(buf), cards ? "%02d:%02d" : "%d:%02d", hour % 12 == 0 ? 12 : hour % 12, minute);
    f.suffix = hour < 12 ? "AM" : "PM";
  } else {
    snprintf(buf, sizeof(buf), "%02d:%02d", hour, minute);
  }
  f.time = buf;
  return f;
}

// What stands unseen left of the time, as wide as the AM or PM right of it, so the digits are centred
// over the date: the same letters while the hour is one digit. A two-digit hour and its AM or PM fill
// the panel's width, with no room for it, and a 24h clock has nothing to balance.
inline std::string clock_balance(const ClockFace &f) { return f.time.size() == 4 ? f.suffix : ""; }

// The time in its five places, each drawn by its own label (page_clock.yaml ck_h1 .. ck_m2): tens
// of hours, hours, the colon, tens of minutes, minutes. "9:05" leaves the tens of hours empty; a
// time that is not "H:MM" or "HH:MM" (the unknown mark) stands in the hour's place alone. A minute
// then redraws only the places it changes.
struct ClockPlaces {
  std::string text[5];
};

inline ClockPlaces clock_places(const std::string &time) {
  ClockPlaces p;
  size_t colon = time.find(':');
  if (colon == std::string::npos || (colon != 1 && colon != 2) || time.size() != colon + 3) {
    p.text[1] = time;
    return p;
  }
  if (colon == 2) p.text[0] = time.substr(0, 1);
  p.text[1] = time.substr(colon - 1, 1);
  p.text[2] = ":";
  p.text[3] = time.substr(colon + 1, 1);
  p.text[4] = time.substr(colon + 2, 1);
  return p;
}

// The flip clock (GET /config's clock_flip; off unless it is true): each digit on a card split
// across its middle, and a digit that changes flips as a split-flap clock's does (flip_card.h).
// do_fetch_config sets it.
inline bool &clock_flip() {
  static bool on = false;
  return on;
}

// A flip's length: the old digit's top half falls to the split in the first half, then the new
// digit's bottom half falls from it in the second. Cards stand FLIP_GAP apart; the split is
// FLIP_SPLIT tall, in the page's colour; a card's corners are FLIP_RADIUS round. The red clock's
// cards are CLOCK_RED_CARD.
static const uint32_t FLIP_MS = 360;
static const int32_t FLIP_GAP = 14, FLIP_SPLIT = 4, FLIP_RADIUS = 14;
static const uint32_t CLOCK_RED_CARD = 0x1c0806;

// A card in the theme: its panel lifted towards its text, so the card stands off the page.
static const double FLIP_CARD_LIFT = 0.08;
inline uint32_t flip_card_colour(uint32_t panel, uint32_t text) { return mix_rgb(text, panel, FLIP_CARD_LIFT); }

// The colon's place, with the flip clock on: a digit wide, less the four gaps between the cards,
// so the face is as wide as without them (a 12h face fills the panel's width with its AM or PM).
// The colon's mark is far narrower than its place, and stays whole and centred.
inline int32_t flip_colon_width(int32_t digit_w) { return digit_w - 4 * FLIP_GAP; }

// Whether a place's change flips its card: from one digit to another. A place that empties or
// fills (the clock losing or getting its time) or the unknown mark is set without a flip.
inline bool flips(const std::string &from, const std::string &to) {
  auto digit = [](const std::string &s) { return s.size() == 1 && s[0] >= '0' && s[0] <= '9'; };
  return digit(from) && digit(to) && from != to;
}

// Where a flip stands, `permille` of FLIP_MS in, on a card `h` tall: the old digit still shows
// above `top` down to the split (its top half, falling) and below `bottom` (its bottom half, which
// the new one's falls over). The first half moves `top` from the card's top to the split,
// speeding up as a falling flap does; the second moves `bottom` from the split to the card's foot,
// slowing as it lands.
struct FlipEdges {
  int32_t top;
  int32_t bottom;
};

inline FlipEdges flip_edges(int32_t permille, int32_t h) {
  int32_t split = h / 2;
  if (permille <= 0) return {0, split};
  if (permille >= 1000) return {split, h};
  if (permille < 500) {
    double t = permille / 500.0;
    return {(int32_t)(t * t * split + 0.5), split};
  }
  double t = (permille - 500) / 500.0;
  double eased = 1 - (1 - t) * (1 - t);
  return {split, split + (int32_t)(eased * (h - split) + 0.5)};
}

// The day of the week (0 Sunday .. 6 Saturday) of a civil date (Gregorian, any year from 1).
inline int weekday(int y, int m, int d) {
  static const int t[] = {0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4};
  if (m < 3) y -= 1;
  return ((y + y / 4 - y / 100 + y / 400 + t[(m - 1) % 12] + d) % 7 + 7) % 7;
}

// The date under the time: "Tuesday, December 8".
inline std::string date_line(int y, int m, int d) {
  static const char *const days[] = {"Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"};
  static const char *const months[] = {"January", "February", "March",     "April",   "May",      "June",
                                       "July",    "August",   "September", "October", "November", "December"};
  if (m < 1 || m > 12 || d < 1 || d > 31) return "";
  return std::string(days[weekday(y, m, d)]) + ", " + months[m - 1] + " " + std::to_string(d);
}

// The civil date and time of an epoch second, `offset_minutes` east of UTC.
struct LocalTime {
  int year = 1970, month = 1, day = 1, hour = 0, minute = 0;
};

inline LocalTime local_time(long long epoch, int offset_minutes) {
  long long t = epoch + offset_minutes * 60LL;
  long long days = t >= 0 ? t / 86400 : -((-t + 86399) / 86400);
  long long secs = t - days * 86400;
  LocalTime lt;
  lt.hour = (int)(secs / 3600);
  lt.minute = (int)(secs % 3600 / 60);
  // Days since 1970-01-01 to a civil date (Howard Hinnant's days_from_civil, inverted).
  long long z = days + 719468;
  long long era = (z >= 0 ? z : z - 146096) / 146097;
  long long doe = z - era * 146097;
  long long yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  long long doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  long long mp = (5 * doy + 2) / 153;
  lt.day = (int)(doy - (153 * mp + 2) / 5 + 1);
  lt.month = (int)(mp < 10 ? mp + 3 : mp - 9);
  lt.year = (int)(yoe + era * 400 + (lt.month <= 2 ? 1 : 0));
  return lt;
}

// The clock's spend, today's and this month's, as it stands at `now` (local): `today` is of the day
// it was read on and `month` of its month, so past midnight, until the next read, today's is unknown,
// not yesterday's under TODAY. The caption says when they are stale
// (clock_caption).
struct ClockSpend {
  double today = NAN, month = NAN;
};

inline ClockSpend clock_spend_at(double today, double month, const std::string &read_at, bool have_time,
                                 long long now, int offset_minutes) {
  long long read = 0;
  if (!have_time || !iso_epoch(read_at, &read)) return {today, month};
  LocalTime n = local_time(now, offset_at(now, offset_minutes)), r = local_time(read, offset_at(read, offset_minutes));
  bool same_month = n.year == r.year && n.month == r.month;
  return {same_month && n.day == r.day ? today : NAN, same_month ? month : NAN};
}

// The caption over a spend figure: "TODAY", or "TODAY, STALE" when the last read failed.
inline std::string clock_caption(const std::string &caption, bool stale) { return stale ? caption + ", STALE" : caption; }

// A spend figure under the clock: "$659.02", or the unknown mark when the overview has none.
inline std::string clock_spend(double usd_value) { return sane_usd(usd_value) ? usd(usd_value) : std::string(UNKNOWN); }

}  // namespace luxtokens_ui
