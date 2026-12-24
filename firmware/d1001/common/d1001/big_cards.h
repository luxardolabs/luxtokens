// The big cards, each a screen of a few figures large enough to read across the room:
//   SPARK (page id `spark`, screen 21): the last 6 h's spend chart filling the screen, the rate now
//     and the 6 h's total (GET /usage/overview, as the HEADER's chart);
//   NOW (`now`, 22): sessions active, today's spend, the rate now and the fullest context, red
//     past the web page's context_hot (GET /usage/overview and /usage/sessions);
//   MONTH (`month`, 23): the month so far against the same days last month, the month's run rate
//     and the last 30 days' spend per day (GET /usage/trends?range=30d&measure=usd&group=day).
// Plain C++ with no LVGL, checked by tests/test_big_cards.cpp; paint_cards.yaml draws them.
#pragma once

#include <cmath>
#include <string>
#include <vector>

#include "sessions_view.h"
#include "spark_chart.h"
#include "trends_view.h"
#include "usage_format.h"

namespace luxtokens_ui {

// ── SPARK ─────────────────────────────────────────────────────────────────────────────────────

// The 6 h's spend: the sum of every band's known buckets; NaN when no bucket is known.
inline double spark_total(const std::vector<SparkBand> &bands) {
  double sum = 0;
  bool any = false;
  for (const SparkBand &b : bands) {
    for (double v : b.usd) {
      if (sane_usd(v)) {
        sum += v;
        any = true;
      }
    }
  }
  return any ? sum : NAN;
}

// ── NOW ───────────────────────────────────────────────────────────────────────────────────────

struct NowFigures {
  double sessions = NAN;    // sessions active (the answer's, those past SESSIONS_MAX included)
  double context = NAN;     // the fullest context in tokens, a session's own or a subagent's
  std::string where;        // its "repo · host", or "repo · host · agent" for a subagent
  bool hot = false;         // context_hot: the web page draws it red
};

// What NOW shows from the last sessions read; nothing known before the first read.
inline NowFigures now_figures(const SessionsRead &r) {
  NowFigures f;
  if (r.read_at.empty()) return f;
  f.sessions = (double)(r.sessions.size() + r.dropped);
  for (const Session &s : r.sessions) {
    std::string at = (s.repo.empty() ? "(none)" : s.repo) + " · " + host_short(s.host);
    // A session's own context counts only once a main request was seen (sessions_view.h).
    if (!s.model.empty() && sane_count(s.context_tokens) &&
        (!std::isfinite(f.context) || s.context_tokens > f.context)) {
      f.context = s.context_tokens;
      f.where = at;
    }
    for (const Subagent &a : s.subagents) {
      if (sane_count(a.tokens) && (!std::isfinite(f.context) || a.tokens > f.context)) {
        f.context = a.tokens;
        f.where = at + " · " + a.label;
      }
    }
  }
  f.hot = context_hot(f.context);
  return f;
}

// ── MONTH ─────────────────────────────────────────────────────────────────────────────────────

struct MonthBar {
  std::string start;      // the day, YYYY-MM-DD
  double total = NAN;     // its spend; NaN when unknown
  bool partial = false;   // today, still filling
};

// The most daily bars MONTH keeps from one answer (it asks for 30).
static const size_t MONTH_BARS_MAX = 62;

// The last GET /usage/trends read for MONTH.
struct MonthRead {
  std::string read_at, first, last;
  std::string month_start, month_end;        // the pulse's days: the month so far
  std::string previous_start, previous_end;  // the pulse's same days last month
  int days = 0;
  bool stale = false, read_once = false;
  double month = NAN, previous = NAN, change = NAN;  // pulse "this month": spend so far, same days before
  double run_rate = NAN;                              // the month's spend carried to its end
  std::vector<MonthBar> bars;
};

inline MonthRead &month_read() {
  static MonthRead r;
  return r;
}

// The query MONTH reads: thirty days of spend per day.
static const char *const MONTH_QUERY = "range=30d&measure=usd&group=day&stack=parts";

// The month so far: the trends answer's, else the overview's month (the same Chicago month).
inline double month_so_far(const MonthRead &r, double overview_month) {
  return sane_usd(r.month) ? r.month : sane_usd(overview_month) ? overview_month : NAN;
}

// "vs Nov 1 – Nov 4": what the change is against, from the pulse's previous days; "" when unknown.
inline std::string month_against(const std::string &previous_start, const std::string &previous_end) {
  if (short_day(previous_start) == UNKNOWN || short_day(previous_end) == UNKNOWN) return "";
  if (previous_start == previous_end) return "vs " + short_day(previous_start);
  return "vs " + short_day(previous_start) + " – " + short_day(previous_end);
}

// The month so far as the web page's header shows a range: "Dec 1 – Dec 4 · 4 days"; "" unknown.
inline std::string month_span(const std::string &start, const std::string &end) {
  long long a = 0, b = 0;
  if (!day_number(start, &a) || !day_number(end, &b) || b < a) return "";
  return span_label(start, end, (int)(b - a + 1));
}

// The chart's top: the nice ceiling of the tallest known bar (0 when none is above zero).
inline double month_top(const std::vector<MonthBar> &bars) {
  double tallest = 0;
  for (const MonthBar &b : bars) tallest = std::max(tallest, known(b.total));
  return nice_ceiling(tallest);
}

// Each bar's height in pixels on a chart `height` tall whose top is `top`; an unknown bar is 0, a
// bar above zero at least 2 so a small day still shows; every bar 0 when there is no top.
inline std::vector<int> month_heights(const std::vector<MonthBar> &bars, double top, int height) {
  std::vector<int> out;
  for (const MonthBar &b : bars) {
    double v = known(b.total);
    if (!(top > 0)) {
      out.push_back(0);
      continue;
    }
    int h = (int)std::lround(v / top * height);
    if (v > 0 && h < 2) h = 2;
    out.push_back(h > height ? height : h);
  }
  return out;
}

// The day's average over the full days (today, still filling, left out), and the best full day.
struct MonthDays {
  double average = NAN;
  double best = NAN;
  std::string best_day;
};

inline MonthDays month_days(const std::vector<MonthBar> &bars) {
  MonthDays d;
  double sum = 0;
  int n = 0;
  for (const MonthBar &b : bars) {
    if (b.partial || !sane_usd(b.total)) continue;
    sum += b.total;
    n++;
    if (!std::isfinite(d.best) || b.total > d.best) {
      d.best = b.total;
      d.best_day = b.start;
    }
  }
  if (n > 0) d.average = sum / n;
  return d;
}

}  // namespace luxtokens_ui
