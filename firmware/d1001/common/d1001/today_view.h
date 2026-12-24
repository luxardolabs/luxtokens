// TODAY (page_today.yaml): GET /api/v1/usage/today as the web page's "today" tables draw it
// (app/templates/web/partials/panel.html; dashboard_view_service cache_panel, latency_lines,
// tool_lines), two to a screen: cache and latency, then tools and code with the hooks line.
// Plain C++ with no LVGL, checked by tests/test_today_view.cpp.
#pragma once

#include <cmath>
#include <string>
#include <vector>

#include "band_rows.h"
#include "usage_format.h"

namespace luxtokens_ui {

// The most rows a section keeps from one answer: what a half-screen table shows (web_half.yaml).
static const size_t TODAY_ROWS_MAX = 18;

struct CacheModel {
  std::string model;
  double read = NAN, hit_percent = NAN, saved_usd = NAN;  // hit_percent 0-100, as the web's
};

struct LatencyModel {
  std::string model;
  double requests = NAN, ttft_p50 = NAN, ttft_p95 = NAN, took_p50 = NAN, took_p95 = NAN;
};

struct ToolUse {
  std::string tool;
  double ran = NAN, rejected = NAN, failed = NAN, ms = NAN, slowest_ms = NAN;
};

struct RepoCode {
  std::string repo;
  double added = NAN, removed = NAN, commits = NAN;
};

// The last GET /usage/today read. A section the server could not read is null in the answer:
// its `*_known` is false and the page says so, as the web page does.
struct TodayRead {
  bool cache_known = false, latency_known = false, tools_known = false, code_known = false,
       hooks_known = false;
  std::vector<CacheModel> cache;
  double cache_hit = NAN, cache_saved = NAN;  // the whole day's, when the answer carries them
  std::vector<LatencyModel> latency;
  std::vector<ToolUse> tools;
  std::vector<RepoCode> code;
  double hook_runs = NAN, hook_ms = NAN;
  std::string read_at;
  bool stale = false;
};

inline TodayRead &today_read() {
  static TodayRead r;
  return r;
}

// A percent to one place, as the web page's pct: 94.3%.
inline std::string pct(double value) {
  if (!std::isfinite(value)) return UNKNOWN;
  std::string s = fmt("%.1f", value);
  return (s == "-0.0" ? "0.0" : s) + "%";
}

// part as a percent of whole, held to 0-100, as the web page's _percent: 0 for an unknown part or
// a whole that is not positive.
inline double percent_of(double part, double whole) {
  if (!std::isfinite(part)) return 0.0;
  if (!(whole > 0)) return 0.0;
  double p = 100.0 * part / whole;
  return (p < 0 ? 0.0 : p > 100 ? 100.0 : p) + 0.0;
}

struct CacheLine {
  std::string model, read, hit, saved;
  int model_colour = 5;
};

inline std::vector<CacheLine> cache_lines(const std::vector<CacheModel> &rows) {
  std::vector<CacheLine> out;
  for (const CacheModel &c : rows) {
    std::string name = model_name(c.model);
    out.push_back({name.empty() ? c.model : name, compact(c.read), pct(c.hit_percent), usd(c.saved_usd),
                   model_color(c.model)});
  }
  return out;
}

// The cache section's aside, as the web page's: "94.3% hit · $12.40 saved"; empty when the answer
// does not carry the day's totals.
inline std::string cache_aside(const TodayRead &t) {
  if (!t.cache_known || (!std::isfinite(t.cache_hit) && !std::isfinite(t.cache_saved))) return "";
  return pct(t.cache_hit) + " hit · " + usd(t.cache_saved) + " saved";
}

struct LatencyLine {
  std::string model, requests, ttft_p50, ttft_p95, took_p50, took_p95;
  int model_colour = 5;
};

inline std::vector<LatencyLine> latency_lines(const std::vector<LatencyModel> &rows) {
  std::vector<LatencyLine> out;
  for (const LatencyModel &l : rows) {
    std::string name = model_name(l.model);
    out.push_back({name.empty() ? l.model : name, count(l.requests), duration(l.ttft_p50), duration(l.ttft_p95),
                   duration(l.took_p50), duration(l.took_p95), model_color(l.model)});
  }
  return out;
}

struct ToolLine {
  std::string tool, runs, rejected, failed, avg, slowest;
};

// As the web page's tool_lines: failures as a whole percent of runs, the average run (ms / runs);
// both unknown with no runs.
inline std::vector<ToolLine> tool_lines(const std::vector<ToolUse> &rows) {
  std::vector<ToolLine> out;
  for (const ToolUse &t : rows) {
    bool ran = std::isfinite(t.ran) && t.ran != 0;
    double fail = (!std::isfinite(t.failed) || !ran) ? NAN : percent_of(t.failed, t.ran);
    double avg = (!std::isfinite(t.ms) || !ran) ? NAN : t.ms / t.ran;
    out.push_back({t.tool, count(t.ran), count(t.rejected), pct0(fail), duration(avg), duration(t.slowest_ms)});
  }
  return out;
}

struct CodeLine {
  std::string repo, added, removed, commits;
};

inline std::vector<CodeLine> code_lines(const std::vector<RepoCode> &rows) {
  std::vector<CodeLine> out;
  for (const RepoCode &c : rows) {
    out.push_back({c.repo, signed_count(c.added, "+"), signed_count(c.removed, "−"), count(c.commits)});
  }
  return out;
}

// Cache: the model's hit rate, of the whole bar.
inline Bar cache_bar(const CacheModel &c) {
  Bar b;
  b.seg[b.n++] = {0, unit(c.hit_percent / 100.0), BAR_MODEL};
  return b;
}

// Latency: the whole request's p50 in the model's colour, on to its p95 faded, against the slowest
// p95 (or p50, where a model has no p95) of the day's models.
inline Bar latency_bar(const LatencyModel &l, const std::vector<LatencyModel> &all) {
  double top = 0;
  for (const LatencyModel &m : all) {
    double v = std::isfinite(m.took_p95) ? m.took_p95 : m.took_p50;
    if (std::isfinite(v) && v > top) top = v;
  }
  Bar b;
  if (!(top > 0)) return b;
  double p50 = unit(l.took_p50 / top), p95 = unit(l.took_p95 / top);
  b.seg[b.n++] = {0, p50, BAR_MODEL};
  if (p95 > p50) b.seg[b.n++] = {p50, p95, BAR_FADED};
  return b;
}

// Tools: the tool's run time against the longest of the day's tools.
inline Bar tool_bar(const ToolUse &t, const std::vector<ToolUse> &all) {
  double top = 0;
  for (const ToolUse &u : all) {
    if (std::isfinite(u.ms) && u.ms > top) top = u.ms;
  }
  Bar b;
  if (!(top > 0)) return b;
  b.seg[b.n++] = {0, unit(t.ms / top), BAR_ACCENT};
  return b;
}

// Code: lines added (ok) then removed (warn), against the repo with the most lines changed.
inline Bar code_bar(const RepoCode &c, const std::vector<RepoCode> &all) {
  auto lines = [](const RepoCode &r) {
    return (std::isfinite(r.added) && r.added > 0 ? r.added : 0.0) +
           (std::isfinite(r.removed) && r.removed > 0 ? r.removed : 0.0);
  };
  double top = 0;
  for (const RepoCode &r : all) top = lines(r) > top ? lines(r) : top;
  Bar b;
  if (!(top > 0)) return b;
  double added = unit((std::isfinite(c.added) && c.added > 0 ? c.added : 0.0) / top);
  double both = unit(lines(c) / top);
  if (added > 0) b.seg[b.n++] = {0, added, BAR_OK};
  if (both > added) b.seg[b.n++] = {added, both, BAR_WARN};
  return b;
}

// The web page's footer line for hooks.
inline std::string hooks_line(const TodayRead &t) {
  if (!t.hooks_known) return "hook figures unavailable right now";
  return "hooks today " + duration(t.hook_ms) + " over " + count(t.hook_runs) + " runs";
}

}  // namespace luxtokens_ui
