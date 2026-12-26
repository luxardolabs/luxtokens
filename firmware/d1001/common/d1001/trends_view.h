// TRENDS (page_trends.yaml, page_when.yaml): GET /api/v1/usage/trends as the web page's Trends
// draws it (app/templates/web/pages/trends.html; trends_view_service, chart_view_service): the
// range, the seven cards against the previous period, the stacked bar chart with its 7-day average,
// the hour-of-the-week heatmap and the calendar. Plain C++ with no LVGL, checked by
// tests/test_trends_view.cpp; paint_trends draws the charts (lv_charts.h) and the heatmaps' cells.
//
// The answer's shape is the draft agreed with backend, until docs/API.md holds it; fetch_trends is
// the one place that reads it.
#pragma once

#include <algorithm>
#include <cctype>
#include <cmath>
#include <map>
#include <string>
#include <vector>

#include "usage_format.h"

namespace luxtokens_ui {

// The web page's buttons, in its order (docs/API.md `range`, `measure`, `group`, `stack`).
static const char *const TREND_RANGES[6] = {"7d", "30d", "90d", "mtd", "last-month", "all"};
static const char *const TREND_MEASURES[3] = {"usd", "tokens", "sessions"};
static const char *const TREND_GROUPS[3] = {"day", "week", "month"};
static const char *const TREND_STACKS[5] = {"parts", "model", "repo", "host", "user"};
// The cards, in the web page's order: the five the page always shows, then the cache's two, as
// web Trends shows them with the tokens measure (the answer sends them whatever the measure).
static const int TREND_CARDS = 7;
static const char *const TREND_METRICS[TREND_CARDS] = {"spend", "tokens", "sessions", "lines", "commits",
                                                       "cache_hit", "cache_saved"};
// Each card's figure: dollars (spend, what caching saved), a percent (the cache hit rate), or a count.
inline const char *trend_card_unit(int card) {
  return card == 0 || card == 6 ? "usd" : card == 5 ? "percent" : "count";
}

// The most bars and calendar days kept from one answer, the newest (a year of days, and its padding).
static const size_t TREND_BARS_MAX = 400;
static const size_t TREND_SERIES_MAX = 8;
static const size_t CALENDAR_DAYS_MAX = 7 * 60;

// The filters, in the API's order (docs/API.md GET /usage/trends: each repeated once per value).
// Repo, the one filtered most, has its own row on the page; the others are in the filter menu.
static const char *const TREND_FILTER_DIMS[8] = {"repo", "host", "model", "skill", "mcp", "effort", "source", "user"};
// What the API keeps of a filter: at most 20 values a dimension, each at most 200 characters.
static const size_t TREND_FILTER_VALUES_MAX = 20;
static const size_t TREND_FILTER_VALUE_CHARS = 200;
// The most values a dimension's row shows, as the web page's menu (FILTER_VALUES_SHOWN).
static const size_t TREND_FILTER_SHOWN = 12;

// `v` when it is one of `options`, else the first option (a button never asks for anything else).
inline std::string one_of(const std::string &v, const char *const *options, size_t n) {
  for (size_t i = 0; i < n; i++) {
    if (v == options[i]) return v;
  }
  return options[0];
}

struct TrendCard {
  double value = NAN, previous = NAN, change = NAN;  // change in percent; NaN when unknown
  bool compared = false;                            // false: "nothing to compare"
};

// A pulse row (this week, this month so far) against the same days before it.
struct TrendPulse {
  std::string label;  // as the answer names it: "this week", "this month"
  TrendCard cards[TREND_CARDS];
};
static const size_t TREND_PULSE_MAX = 2;

struct TrendSeries {
  std::string key, label, colour;  // colour: a palette key (seg-1, m-2, ...)
};

struct TrendBar {
  std::string start;          // the bar's first day, YYYY-MM-DD
  double total = NAN;
  std::vector<double> parts;  // one per series, bottom first; NaN unknown
  bool partial = false;       // its day (week, month) is still going on
};

struct TrendDay {
  std::string date;  // YYYY-MM-DD
  double value = NAN;
  bool has_data = true;
};

struct TrendsRead {
  // The page's choices (its buttons); the next read asks for them.
  std::string range = "30d", measure = "usd", group = "day", stack = "parts";
  // The filters chosen: dimension -> values, in the order tapped.
  std::map<std::string, std::vector<std::string>> filters;
  // The values the answer offers for each dimension, most spent first.
  std::map<std::string, std::vector<std::string>> options;
  bool menu_open = false;  // the filter menu (web_filters.yaml) shows
  // The answer.
  std::string unit = "usd";  // usd or count
  std::string first, last;   // the range's first and last day
  int days = 0;
  TrendCard cards[TREND_CARDS];
  std::vector<TrendPulse> pulse;  // at most TREND_PULSE_MAX
  double run_rate = NAN;          // this month carried to its end; NaN in its first hour
  std::vector<TrendSeries> series;
  std::vector<TrendBar> bars;  // the newest TREND_BARS_MAX
  bool bars_cut = false;       // the range has older ones, which the title says
  std::vector<double> avg7;  // one per bar, NaN where none; empty when the chart has no line
  std::string line_label;
  double hour_week[7][24] = {};  // spend by weekday (Monday first) and local hour
  bool hours_known = false;
  std::string hours_note;  // why the answer has no hours, as the server says it
  std::vector<TrendDay> calendar;
  std::string read_at;
  bool stale = false, loading = false, read_once = false;
};

inline TrendsRead &trends_read() {
  static TrendsRead r;
  return r;
}

// Whether paint_trends draws `page` (TRENDS 19, WHEN 20, DAYS 24) with `active` on screen: with one
// of the three on screen, only that one, since each is painted again when it comes up
// (rotation_show) and the others' cells and labels would cost the loop unseen; on any other screen
// (a palette from GET /config), all three.
inline bool trends_paints(int active, int page) {
  bool trends_page = active == 19 || active == 20 || active == 24;
  return !trends_page || active == page;
}

// A tap on one of the page's buttons: `field` (range, measure, group, stack) takes `value`, held
// to the values the server knows, and the next read asks for it; the page says it is reading.
inline void trends_pick(const std::string &field, const std::string &value) {
  TrendsRead &r = trends_read();
  std::string *slot = nullptr;
  std::string picked;
  if (field == "range") {
    slot = &r.range;
    picked = one_of(value, TREND_RANGES, 6);
  } else if (field == "measure") {
    slot = &r.measure;
    picked = one_of(value, TREND_MEASURES, 3);
  } else if (field == "group") {
    slot = &r.group;
    picked = one_of(value, TREND_GROUPS, 3);
  } else if (field == "stack") {
    slot = &r.stack;
    picked = one_of(value, TREND_STACKS, 5);
  }
  if (slot == nullptr || *slot == picked) return;
  *slot = picked;
  r.loading = true;
}

inline bool filter_dimension(const std::string &dimension) {
  for (const char *d : TREND_FILTER_DIMS) {
    if (dimension == d) return true;
  }
  return false;
}

// A tap on a filter value: it joins `dimension`'s filter, or leaves it when already there; the
// next read asks for it. An unknown dimension, an empty value, one longer than the API keeps, or
// a value past the API's count changes nothing.
inline void trends_toggle_filter(const std::string &dimension, const std::string &value) {
  if (!filter_dimension(dimension) || value.empty() || value.size() > TREND_FILTER_VALUE_CHARS) return;
  TrendsRead &r = trends_read();
  std::vector<std::string> &values = r.filters[dimension];
  auto at = std::find(values.begin(), values.end(), value);
  if (at != values.end()) {
    values.erase(at);
  } else if (values.size() < TREND_FILTER_VALUES_MAX) {
    values.push_back(value);
  } else {
    return;
  }
  if (values.empty()) r.filters.erase(dimension);
  r.loading = true;
}

// The repo row's "all", and a chip's cross: `dimension`'s filter is dropped.
inline void trends_clear_filter(const std::string &dimension) {
  TrendsRead &r = trends_read();
  if (r.filters.erase(dimension) > 0) r.loading = true;
}

// The chips' "clear all".
inline void trends_clear_filters() {
  TrendsRead &r = trends_read();
  if (r.filters.empty()) return;
  r.filters.clear();
  r.loading = true;
}

// A value in a query string: every byte but the unreserved ones percent-escaped.
inline std::string query_value(const std::string &value) {
  static const char *const hex = "0123456789ABCDEF";
  std::string out;
  for (unsigned char c : value) {
    if (std::isalnum(c) || c == '-' || c == '.' || c == '_' || c == '~') {
      out += (char)c;
    } else {
      out += '%';
      out += hex[c >> 4];
      out += hex[c & 15];
    }
  }
  return out;
}

// The query string for the page's choices and filters (docs/API.md GET /usage/trends).
inline std::string trends_query(const TrendsRead &r) {
  std::string q = "range=" + one_of(r.range, TREND_RANGES, 6) + "&measure=" + one_of(r.measure, TREND_MEASURES, 3) +
                  "&group=" + one_of(r.group, TREND_GROUPS, 3) + "&stack=" + one_of(r.stack, TREND_STACKS, 5);
  for (const char *d : TREND_FILTER_DIMS) {
    auto it = r.filters.find(d);
    if (it == r.filters.end()) continue;
    for (const std::string &v : it->second) q += std::string("&") + d + "=" + query_value(v);
  }
  return q;
}

// A filter chosen, as the web page's chip: "repo luxtokens ×"; a tap takes it out.
struct FilterChip {
  std::string dimension, value;
};

inline std::vector<FilterChip> filter_chips(const TrendsRead &r) {
  std::vector<FilterChip> chips;
  for (const char *d : TREND_FILTER_DIMS) {
    auto it = r.filters.find(d);
    if (it == r.filters.end()) continue;
    for (const std::string &v : it->second) chips.push_back({d, v});
  }
  return chips;
}

// A dimension's values as buttons, as the web page's filter group.
struct FilterOption {
  std::string label;
  bool selected = false;
};

struct FilterGroup {
  std::string dimension;
  std::vector<FilterOption> values;
};

// `dimension`'s values: the answer's, most spent first, at most TREND_FILTER_SHOWN, then each
// chosen one it left out (as the web page's _filter_groups).
inline FilterGroup filter_group(const TrendsRead &r, const std::string &dimension) {
  FilterGroup g;
  g.dimension = dimension;
  std::vector<std::string> chosen;
  auto chosen_it = r.filters.find(dimension);
  if (chosen_it != r.filters.end()) chosen = chosen_it->second;
  auto chose = [&](const std::string &v) { return std::find(chosen.begin(), chosen.end(), v) != chosen.end(); };
  auto offered_it = r.options.find(dimension);
  if (offered_it != r.options.end()) {
    for (const std::string &v : offered_it->second) {
      if (g.values.size() >= TREND_FILTER_SHOWN) break;
      g.values.push_back({v, chose(v)});
    }
  }
  for (const std::string &v : chosen) {
    bool shown = false;
    for (const FilterOption &o : g.values) shown = shown || o.label == v;
    if (!shown) g.values.push_back({v, true});
  }
  return g;
}

// The filter menu: every dimension but repo whose values filter something (two or more, or one
// chosen), in the API's order.
inline std::vector<FilterGroup> filter_menu(const TrendsRead &r) {
  std::vector<FilterGroup> menu;
  for (const char *d : TREND_FILTER_DIMS) {
    if (std::string(d) == "repo") continue;
    FilterGroup g = filter_group(r, d);
    if (g.values.size() < 2 && r.filters.count(d) == 0) continue;
    menu.push_back(g);
  }
  return menu;
}

// The repo row on the page: "all" (no repo filter) first, then the repos as filter_group.
inline FilterGroup repo_row(const TrendsRead &r) {
  FilterGroup g = filter_group(r, "repo");
  g.values.insert(g.values.begin(), FilterOption{"all", r.filters.count("repo") == 0});
  return g;
}

// The chart's title, as the web page's: "spend per day", and which bars it shows when the range has
// more than it draws, left out here or by the server: "spend per day · newest 400".
inline std::string chart_title(const TrendsRead &r) {
  std::string m = r.measure == "tokens" ? "tokens" : r.measure == "sessions" ? "sessions" : "spend";
  return m + " per " + one_of(r.group, TREND_GROUPS, 3) +
         (r.bars_cut || (r.group == "day" && r.bars.size() >= TREND_BARS_MAX && r.days > (int)r.bars.size()) ? " · newest " + std::to_string(r.bars.size()) : std::string());
}

// ── Formats ────────────────────────────────────────────────────────────────────────────────────

// A figure in its unit, as the web page's amount macro: dollars to the cent, a percent to one place
// (the web page's pct), else compact.
inline std::string amount(double value, const std::string &unit) {
  if (unit == "percent") return std::isfinite(value) ? fmt("%.1f", value) + "%" : std::string(UNKNOWN);
  return unit == "usd" ? usd(value) : compact(value);
}

// A chart's gridline label: compact, and dollars that are not whole under $1,000 to the cent, as the
// web page's, so half of $25.00 reads $12.50.
inline std::string tick_label(double value, const std::string &unit) {
  if (unit != "usd") return compact(value);
  if (std::fabs(value) < 1000 && value != std::floor(value)) return usd(value);
  return "$" + compact(value);
}

// A change against the previous period, as the web page's change_pct: ▲ 12%, ▼ 8%, ±0% under
// half a percent; – when there is nothing to compare; compact from 10,000% (a period after
// next to nothing).
inline std::string change_pct(double value) {
  if (!std::isfinite(value)) return UNKNOWN;
  if (std::fabs(value) < 0.5) return "±0%";
  // From 10,000% on, compact (▲ 99.0M%), so it fits a card's line.
  std::string n = std::fabs(value) >= 9999.5 ? compact(std::fabs(value)) : grouped(fmt("%.0f", std::fabs(value)));
  return std::string(value > 0 ? "▲ " : "▼ ") + n + "%";
}

// Whether a change is good, bad or too small to call, as the web page's trend: more spend or
// tokens is bad, more of anything else good.
inline std::string trend(double change, const std::string &metric) {
  if (!std::isfinite(change) || std::fabs(change) < 0.5) return "flat";
  bool cost = metric == "spend" || metric == "tokens";
  bool worse = cost ? change > 0 : change < 0;
  return worse ? "bad" : "good";
}

// A pulse figure, short enough for a card's column: "week $2.3k ▲ 12%". The label drops the
// answer's "this "; money is compact too.
struct PulseFigure {
  std::string label, value, change;
  std::string how = "flat";  // trend(): good, bad or flat; "flat" with nothing to compare
};

inline PulseFigure pulse_figure(const TrendPulse &p, int metric) {
  PulseFigure f;
  f.label = p.label.rfind("this ", 0) == 0 ? p.label.substr(5) : p.label;
  if (metric < 0 || metric >= TREND_CARDS) return f;
  const TrendCard &c = p.cards[metric];
  const std::string unit = trend_card_unit(metric);
  f.value = unit == "usd" && sane_count(c.value) ? "$" + compact(c.value)
            : unit == "percent"                  ? amount(c.value, unit)
                                                 : compact(c.value);
  f.change = c.compared ? change_pct(c.change) : UNKNOWN;
  if (c.compared) f.how = trend(c.change, TREND_METRICS[metric]);
  return f;
}

// How a pulse row's first figure names its period and shows its change, the widest form first: the
// period whole ("week"), then short ("wk"), each with its change spaced ("▲ 12%"), then closed up
// ("▲12%"). Both rows take the widest form that fits them both (paint_trends).
static const int PULSE_FORMS = 4;
struct PulseHead {
  std::string label, change;
};
inline PulseHead pulse_head(const PulseFigure &f, int form) {
  PulseHead h = {f.label, f.change};
  if (form >= 2) h.label = f.label == "week" ? "wk" : f.label == "month" ? "mo" : f.label;
  if (form % 2 == 1) {
    size_t gap = h.change.find(' ');
    if (gap != std::string::npos) h.change.erase(gap, 1);
  }
  return h;
}

// The web page's compare line's run rate: "month on pace for $16,010.41"; empty when unknown.
inline std::string run_rate_line(double run_rate) {
  if (!std::isfinite(run_rate)) return "";
  return "month on pace for " + usd(run_rate);
}

inline const char *month_abbr(int month) {
  static const char *const names[12] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun",
                                        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
  return month >= 1 && month <= 12 ? names[month - 1] : "";
}

inline bool parse_day(const std::string &day, int *y, int *m, int *d) {
  int used = 0;
  if (sscanf(day.c_str(), "%4d-%2d-%2d%n", y, m, d, &used) != 3 || used != 10 || day.size() != 10) return false;
  return *m >= 1 && *m <= 12 && *d >= 1 && *d <= 31;
}

// "Dec 4", as the web page's _day.
inline std::string short_day(const std::string &day) {
  int y, m, d;
  if (!parse_day(day, &y, &m, &d)) return UNKNOWN;
  return std::string(month_abbr(m)) + " " + std::to_string(d);
}

// The range as the web page's header shows it (_span): "Nov 5 – Dec 4 · 30 days", with the years
// when it crosses one, "Dec 4 · 1 day" for a single day.
inline std::string span_label(const std::string &first, const std::string &last, int days) {
  int fy, fm, fd, ly, lm, ld;
  if (!parse_day(first, &fy, &fm, &fd) || !parse_day(last, &ly, &lm, &ld)) return "";
  std::string a = short_day(first), b = short_day(last);
  if (fy != ly) {
    a += ", " + std::to_string(fy);
    b += ", " + std::to_string(ly);
  }
  std::string shown = days == 1 ? a : a + " – " + b;
  return shown + " · " + std::to_string(days) + (days == 1 ? " day" : " days");
}

// ── The bar chart (chart_view_service._bar_chart) ─────────────────────────────────────────────

inline double known(double v) { return std::isfinite(v) && v > 0 ? v : 0.0; }

// The chart's top: the nice ceiling of the tallest bar (its known parts) and of the line.
inline double chart_top(const std::vector<TrendBar> &bars, const std::vector<double> &line) {
  double tallest = 0;
  for (const TrendBar &b : bars) {
    double h = 0;
    for (double p : b.parts) h += known(p);
    tallest = std::max(tallest, h);
  }
  for (double v : line) tallest = std::max(tallest, known(v));
  return nice_ceiling(tallest);
}

// `count` labels' indexes spread over `n` bars, the first and last among them (_spread).
inline std::vector<size_t> spread(size_t n, size_t count) {
  std::vector<size_t> out;
  if (n <= count) {
    for (size_t i = 0; i < n; i++) out.push_back(i);
    return out;
  }
  for (size_t i = 0; i < count; i++) {
    size_t pick = (size_t)std::nearbyint((double)i * (n - 1) / (count - 1));
    if (out.empty() || out.back() != pick) out.push_back(pick);
  }
  return out;
}

// A bar's x label: the web page labels day and week bars by their first day, month bars by month.
inline std::string bar_label(const std::string &start, const std::string &group) {
  int y, m, d;
  if (!parse_day(start, &y, &m, &d)) return "";
  if (group == "month") return std::string(month_abbr(m)) + (m == 1 ? " " + std::to_string(y) : "");
  return short_day(start);
}

// ── The heatmaps (chart_view_service levels, positions, _shade, _level) ────────────────────────

// The value each shade from 1 to 4 starts at: the smallest value above zero, then the quartiles of
// the values above zero.
inline std::vector<double> heat_levels(const std::vector<double> &values) {
  std::vector<double> positive;
  for (double v : values) {
    if (std::isfinite(v) && v > 0) positive.push_back(v);
  }
  if (positive.empty()) return {};
  std::sort(positive.begin(), positive.end());
  std::vector<double> out = {positive[0]};
  for (double q : {0.25, 0.5, 0.75}) {
    size_t i = std::min(positive.size() - 1, (size_t)((double)positive.size() * q));
    out.push_back(positive[i]);
  }
  return out;
}

// Each value above zero's place on the heat scale, 0 to 1: its percentile rank among them (equal
// values share the mean of their ranks; a single value sits at the top).
inline std::map<double, double> heat_positions(const std::vector<double> &values) {
  std::vector<double> positive;
  for (double v : values) {
    if (std::isfinite(v) && v > 0) positive.push_back(v);
  }
  std::map<double, double> out;
  if (positive.empty()) return out;
  std::sort(positive.begin(), positive.end());
  if (positive.size() == 1) {
    out[positive[0]] = 1.0;
    return out;
  }
  std::map<double, std::pair<double, int>> ranks;
  for (size_t i = 0; i < positive.size(); i++) {
    ranks[positive[i]].first += (double)i;
    ranks[positive[i]].second += 1;
  }
  double top = (double)(positive.size() - 1);
  for (const auto &r : ranks) out[r.first] = r.second.first / r.second.second / top;
  return out;
}

// 0 (nothing) to 4 (the most), as _level.
inline int heat_level(double value, const std::vector<double> &starts) {
  if (!std::isfinite(value) || value <= 0 || starts.empty()) return 0;
  int n = 0;
  for (double s : starts) n += value >= s ? 1 : 0;
  return std::max(1, n);
}

// The colour of a cell above zero, as the web page's .cell.s<stop>: between --h(stop+1) and
// --h(stop+2) by how far along the scale its rank is (`h` holds --h1..--h4). Mixed in sRGB; the
// web page mixes in oklab, so a cell between two stops can differ slightly in tone.
inline uint32_t heat_colour(double value, const std::map<double, double> &places, const uint32_t h[4]) {
  auto at = places.find(value);
  if (at == places.end()) return h[0];
  double along = at->second * 3;
  int stop = std::min((int)along, 2);
  double t = std::round((along - stop) * 1000) / 1000;
  uint32_t a = h[stop], b = h[stop + 1];
  auto ch = [&](int shift) {
    double x = ((a >> shift) & 0xff) * (1 - t) + ((b >> shift) & 0xff) * t;
    return (uint32_t)std::lround(x) << shift;
  };
  return ch(16) | ch(8) | ch(0);
}

// The calendar's grid: at least CALENDAR_WEEKS week columns (Monday on top) ending with the last
// day's week, the weeks before the first day blank. Each cell: its week column, weekday row, the
// day's index in `days` (-1 for a blank padding day).
static const int CALENDAR_WEEKS = 53;

struct CalendarCell {
  int week, weekday, day;  // day: index in the answer's days, -1 for padding
};

// Days since the epoch of a YYYY-MM-DD (utc_epoch / 86400); false when it does not parse.
inline bool day_number(const std::string &day, long long *out) {
  int y, m, d;
  if (!parse_day(day, &y, &m, &d)) return false;
  *out = utc_epoch(y, m, d, 0, 0, 0) / 86400;
  return true;
}

// Monday 0 .. Sunday 6 of a day number (1970-01-01 was a Thursday).
inline int weekday_of(long long day) { return (int)(((day + 3) % 7 + 7) % 7); }

// A calendar the page can draw: every day parses, each after the one before, and the first to the
// last spans no more than CALENDAR_DAYS_MAX days. Anything else (a hostile or broken answer) draws
// nothing: the grid's padding and its month labels grow with the span, not with the days sent.
inline bool calendar_valid(const std::vector<TrendDay> &days) {
  long long prev = 0, first = 0;
  for (size_t i = 0; i < days.size(); i++) {
    long long d = 0;
    if (!day_number(days[i].date, &d)) return false;
    if (i == 0) first = d;
    else if (d <= prev) return false;
    prev = d;
  }
  return days.empty() || prev - first < (long long)CALENDAR_DAYS_MAX;
}

inline std::vector<CalendarCell> calendar_cells(const std::vector<TrendDay> &days, int *weeks) {
  std::vector<CalendarCell> out;
  *weeks = 0;
  long long first = 0, last = 0;
  if (days.empty() || !calendar_valid(days) || !day_number(days.front().date, &first) ||
      !day_number(days.back().date, &last))
    return out;
  long long last_week = last - weekday_of(last);
  long long start = std::min(first - weekday_of(first), last_week - 7LL * (CALENDAR_WEEKS - 1));
  for (long long d = start; d < first; d++) {
    out.push_back({(int)((d - start) / 7), weekday_of(d), -1});
  }
  for (size_t i = 0; i < days.size(); i++) {
    long long d = 0;
    if (!day_number(days[i].date, &d) || d < start) continue;
    out.push_back({(int)((d - start) / 7), weekday_of(d), (int)i});
  }
  for (const CalendarCell &c : out) *weeks = std::max(*weeks, c.week + 1);
  return out;
}

// DAYS draws the calendar in two bands of weeks so it fills the screen: the first
// calendar_half(weeks) weeks above, the rest below, the `half` columns of a band sharing `width`
// px side to side. Column `col` starts at x and is w wide, `gap` px before the next; the last
// column's gap ends at `width`.
inline int calendar_half(int weeks) { return weeks > 0 ? (weeks + 1) / 2 : 0; }
inline void calendar_column(int col, int half, int width, int gap, int *x, int *w) {
  *x = half > 0 ? col * width / half : 0;
  *w = half > 0 ? (col + 1) * width / half - *x - gap : 0;
}

// The civil date of a day number (Howard Hinnant's days-to-civil).
inline void civil(long long day, int *y, int *m, int *d) {
  long long z = day + 719468, era = (z >= 0 ? z : z - 146096) / 146097, doe = z - era * 146097;
  long long yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365, yy = yoe + era * 400;
  long long doy = doe - (365 * yoe + yoe / 4 - yoe / 100), mp = (5 * doy + 2) / 153;
  *d = (int)(doy - (153 * mp + 2) / 5 + 1);
  *m = (int)(mp < 10 ? mp + 3 : mp - 9);
  *y = (int)(yy + (*m <= 2));
}

struct MonthLabel {
  int week;
  std::string text;
};

// The calendar's month labels, as the web page's: each month named over the week of its first
// days (a day 1-7 starts it), the first month shown named wherever it starts; padding weeks too.
inline std::vector<MonthLabel> calendar_months(const std::vector<TrendDay> &days) {
  std::vector<MonthLabel> out;
  long long first = 0, last = 0;
  if (days.empty() || !calendar_valid(days) || !day_number(days.front().date, &first) ||
      !day_number(days.back().date, &last))
    return out;
  long long last_week = last - weekday_of(last);
  long long start = std::min(first - weekday_of(first), last_week - 7LL * (CALENDAR_WEEKS - 1));
  std::vector<int> seen;
  for (long long d = start; d <= last; d++) {
    int y, m, dd;
    civil(d, &y, &m, &dd);
    int key = y * 12 + m;
    if (std::find(seen.begin(), seen.end(), key) != seen.end()) continue;
    if (dd <= 7 || seen.empty()) {
      seen.push_back(key);
      int week = (int)((d - start) / 7);
      // A week holding one month's end and the next's 1st is named for the later, as the web page's.
      if (!out.empty() && out.back().week == week) out.back().text = month_abbr(m);
      else out.push_back({week, month_abbr(m)});
    }
  }
  return out;
}

// WHEN's insights, under its grid: what the hour-of-the-week spend says at a glance. Each has its
// label, its figure and a dim note; all "–" when the range spent nothing, or when the server could not
// read the hours (`known`, or an hour unknown with none spent), which the note tells apart.
static const char *const WEEKDAY_NAMES[7] = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"};
// Working hours, as the insight counts them: Monday to Friday, WORK_FROM up to WORK_TO.
static const int WORK_FROM = 9, WORK_TO = 18;

struct WhenInsight {
  std::string label, value, note;
};

inline std::string whole_pct(double part, double total) {
  char buf[16];
  snprintf(buf, sizeof(buf), "%.0f%%", total > 0 ? part / total * 100.0 : 0.0);
  return buf;
}

inline std::vector<WhenInsight> when_insights(const double (&week)[7][24], bool known = true) {
  double total = 0, peak = -1, work = 0, by_day[7] = {}, by_hour[24] = {};
  int peak_d = 0, peak_h = 0;
  for (int d = 0; d < 7; d++) {
    for (int h = 0; h < 24; h++) {
      if (!std::isfinite(week[d][h])) known = false;
      double v = std::isfinite(week[d][h]) && week[d][h] > 0 ? week[d][h] : 0;
      total += v;
      by_day[d] += v;
      by_hour[h] += v;
      if (d < 5 && h >= WORK_FROM && h < WORK_TO) work += v;
      if (v > peak) {
        peak = v;
        peak_d = d;
        peak_h = h;
      }
    }
  }
  std::string hours = hour_label(WORK_FROM) + "–" + hour_label(WORK_TO);
  if (!(total > 0)) {
    return {{"PEAK HOUR", UNKNOWN, known ? "no spend in the range" : "no hours to show"},
            {"BUSIEST DAY", UNKNOWN, ""},
            {"BUSIEST TIME", UNKNOWN, ""},
            {"WORKING HOURS", UNKNOWN, "Mon–Fri " + hours}};
  }
  int day = 0, hour = 0;
  for (int d = 1; d < 7; d++) {
    if (by_day[d] > by_day[day]) day = d;
  }
  for (int h = 1; h < 24; h++) {
    if (by_hour[h] > by_hour[hour]) hour = h;
  }
  return {{"PEAK HOUR", std::string(WEEKDAY_NAMES[peak_d]) + " " + hour_label(peak_h), usd(peak) + " in that hour"},
          {"BUSIEST DAY", WEEKDAY_NAMES[day], whole_pct(by_day[day], total) + " of the spend"},
          {"BUSIEST TIME", hour_label(hour), whole_pct(by_hour[hour], total) + " of the spend"},
          {"WORKING HOURS", whole_pct(work, total), "of the spend, Mon–Fri " + hours}};
}

// WHEN's cards for what was read; before the first read they claim nothing.
inline std::vector<WhenInsight> when_cards(const TrendsRead &t) {
  auto cards = when_insights(t.hour_week, t.hours_known);
  if (!t.read_once) cards[0].note.clear();
  return cards;
}

// What WHEN says in its grid's place when the grid draws no hour (`empty`): the server's reason when
// it sent no hours, and "nothing" only of hours it knows. Empty when there is nothing to say.
inline std::string when_none(const TrendsRead &t, bool empty) {
  if (!empty || !t.read_once) return "";
  bool known = t.hours_known;
  for (auto &day : t.hour_week) {
    for (double v : day) known = known && std::isfinite(v);
  }
  if (known) return "Nothing in this range.";
  return t.hours_note.empty() ? "The hours could not be read." : t.hours_note;
}

}  // namespace luxtokens_ui
