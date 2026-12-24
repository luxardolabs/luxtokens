// INSIGHTS (page id `insights`, page_insights.yaml): GET /api/v1/usage/insights as a desk glance at
// the web's Insights page over the last day: what needs a look (Today's alert lines), then the
// hooks by time, the tools by runs (their failures beside), the subagent types and the skills, each
// a row per item with a bar against the section's largest, and the day's compactions in the top
// bar. Plain C++ with no LVGL, checked by tests/test_insights_view.cpp.
#pragma once

#include <algorithm>
#include <cmath>
#include <string>
#include <vector>

#include "band_rows.h"
#include "usage_format.h"

namespace luxtokens_ui {

// The rows each list of the answer holds at most (the server's INSIGHT_ROWS), and the alert lines
// the display keeps.
static const size_t INSIGHT_ROWS_MAX = 8;
static const size_t INSIGHT_ALERTS_MAX = 8;

struct InsightRow {
  std::string name;
  double runs = NAN;      // hooks, tools, subagent types: runs; skills: times used
  double total_ms = NAN;  // hooks: their time in all
  double failed = NAN;    // tools: runs that failed
  double p50_ms = NAN, p90_ms = NAN;  // a typical and a slow run; NaN where untimed
  bool hot = false;       // past a threshold (settings.thresholds)
};

struct InsightsRead {
  std::vector<InsightRow> hooks, tools, agents, skills;
  double compactions = NAN;
  std::vector<std::string> alerts;
  std::string read_at;
  bool stale = false;
  bool read_once = false;  // an answer has been read since the display started
};

inline InsightsRead &insights_read() {
  static InsightsRead r;
  return r;
}

// The four sections, in the page's order (page_insights.yaml): which list each draws.
enum class InsightSection { Hooks = 0, Tools = 1, Agents = 2, Skills = 3 };

// The section's heading and what it says when its list is empty, as the web page's.
inline const char *insight_title(InsightSection s) {
  static const char *const titles[4] = {"HOOKS", "TOOLS", "SUBAGENTS", "SKILLS"};
  return titles[(int)s];
}
inline const char *insight_aside(InsightSection s) {
  static const char *const asides[4] = {"by time · runs", "by runs · failed", "by runs · typical", "by times used"};
  return asides[(int)s];
}
inline const char *insight_empty(InsightSection s) {
  static const char *const empties[4] = {"no hook ran", "no tool ran", "no subagent ran", "no skill used"};
  return empties[(int)s];
}

inline const std::vector<InsightRow> &insight_rows(const InsightsRead &r, InsightSection s) {
  switch (s) {
    case InsightSection::Hooks: return r.hooks;
    case InsightSection::Tools: return r.tools;
    case InsightSection::Agents: return r.agents;
    default: return r.skills;
  }
}

// One row of a section: its name, its figure (what its bar measures) and a dim second figure, its
// bar as a fraction 0-1 of the section's largest (NaN: no bar), and whether it is past a threshold
// (name and figure in warn, as the web page's .hot). The closing line says how many more.
struct InsightLine {
  std::string name, figure, second;
  double frac = NAN;
  bool hot = false;
  bool second_hot = false;
  bool more = false;
};

// What a row's bar measures in its section: a hook's time, a tool's or subagent type's runs, a
// skill's times used.
inline double insight_measure(const InsightRow &r, InsightSection s) {
  return s == InsightSection::Hooks ? r.total_ms : r.runs;
}

// A section's lines, in the server's order (its largest first), at most `max_lines`: when the
// list has more, the last line says how many.
inline std::vector<InsightLine> insight_lines(const std::vector<InsightRow> &rows, InsightSection s, size_t max_lines) {
  std::vector<InsightLine> out;
  if (max_lines == 0 || rows.empty()) return out;
  double largest = 0;
  for (const InsightRow &r : rows) {
    double v = insight_measure(r, s);
    if (std::isfinite(v)) largest = std::max(largest, v);
  }
  bool cut = rows.size() > max_lines;
  size_t shown = cut ? max_lines - 1 : rows.size();
  for (size_t i = 0; i < shown; i++) {
    const InsightRow &r = rows[i];
    InsightLine l;
    l.name = r.name;
    double v = insight_measure(r, s);
    l.frac = std::isfinite(v) && largest > 0 ? std::min(1.0, std::max(0.0, v / largest)) : NAN;
    l.hot = r.hot;
    switch (s) {
      case InsightSection::Hooks:
        l.figure = duration(r.total_ms);
        l.second = count(r.runs);
        break;
      case InsightSection::Tools:
        l.figure = count(r.runs);
        l.second = count(r.failed);
        l.second_hot = r.hot;
        break;
      case InsightSection::Agents:
        l.figure = count(r.runs);
        l.second = duration(r.p50_ms);
        break;
      default:
        l.figure = count(r.runs);
        break;
    }
    out.push_back(l);
  }
  if (cut) {
    InsightLine more;
    more.more = true;
    more.name = "+" + std::to_string(rows.size() - shown) + " more";
    out.push_back(more);
  }
  return out;
}

// A line's bar: its share of the section's largest in the accent, or in warn when it is hot; none
// for the closing line or a row with nothing to measure.
inline Bar insight_bar(const InsightLine &l) {
  Bar b;
  if (l.more || !std::isfinite(l.frac) || l.frac <= 0) return b;
  b.seg[b.n++] = {0, unit(l.frac), l.hot ? BAR_WARN : BAR_ACCENT};
  return b;
}

// The alert lines the page shows, at most `max_lines`: when there are more, the last says how many.
inline std::vector<std::string> insight_alerts(const std::vector<std::string> &alerts, size_t max_lines) {
  std::vector<std::string> out;
  if (max_lines == 0) return out;
  bool cut = alerts.size() > max_lines;
  size_t shown = cut ? max_lines - 1 : alerts.size();
  out.assign(alerts.begin(), alerts.begin() + (long)shown);
  if (cut) {
    size_t left = alerts.size() - shown;
    out.push_back("+" + std::to_string(left) + (left == 1 ? " more needs a look" : " more need a look"));
  }
  return out;
}

// The top bar's aside: the span, and the day's compactions once read.
inline std::string insight_top_aside(const InsightsRead &r) {
  std::string aside = "last day";
  if (std::isfinite(r.compactions)) {
    aside += " · " + count(r.compactions) + (r.compactions == 1 ? " compaction" : " compactions");
  }
  return aside;
}

}  // namespace luxtokens_ui
