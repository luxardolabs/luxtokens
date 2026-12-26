// The device API's usage answers (docs/API.md "Usage reads"), read into each page's state: one
// parser per route, run by the route's fetch script on the device (fetch_*.yaml, on the document
// ESPHome's json::parse_json built), by the simulator on saved answers (`-s host_data dev`), by
// `make dev-check` on dev's real answers, and by tests/test_answers.cpp. Every answer is
// {"data": {...}}; a parser returns false for one it cannot read, and the page keeps what it showed.
// A figure the server could not read (null, a string, a number past its sane bound) is unknown
// (NaN), as the web page shows it.
#pragma once

#include <ArduinoJson.h>

#include <algorithm>
#include <cmath>
#include <string>
#include <vector>

#include "big_cards.h"
#include "breakdown_view.h"
#include "host_view.h"
#include "insights_view.h"
#include "requests_view.h"
#include "sessions_view.h"
#include "spark_chart.h"
#include "today_view.h"
#include "trends_view.h"
#include "usage_format.h"

namespace luxtokens_ui {

// The settings version every usage answer carries (config_version.h), or "".
inline std::string answer_config_version(JsonObject env) {
  JsonObject root = env["data"];
  if (root.isNull()) return "";
  return root["config_version"] | "";
}

namespace answer {

inline std::string text(JsonVariant v) { return v.is<const char *>() ? v.as<std::string>() : ""; }

// A JSON number within MAX_USD, else unknown.
inline double money(JsonVariant v) {
  if (!v.is<double>()) return NAN;
  double d = v.as<double>();
  return sane_usd(d) ? d : NAN;
}

// A JSON number within MAX_COUNT, else unknown.
inline double tally(JsonVariant v) {
  if (!v.is<double>()) return NAN;
  double d = v.as<double>();
  return sane_count(d) ? d : NAN;
}

// A finite number within MAX_COUNT either side of 0 (a change in percent), else unknown.
inline double signed_figure(JsonVariant v) {
  if (!v.is<double>()) return NAN;
  double d = v.as<double>();
  return std::isfinite(d) && std::fabs(d) <= MAX_COUNT ? d : NAN;
}

// A percent held to 0-100, else unknown.
inline double percent(JsonVariant v) {
  if (!v.is<double>()) return NAN;
  double d = v.as<double>();
  return std::isfinite(d) && d >= 0 && d <= 100 ? d : NAN;
}

}  // namespace answer

// GET /usage/overview: the header's figures, the share bar and the spark's series.
struct OverviewRead {
  double today = NAN, week = NAN, month = NAN, rate = NAN;
  std::string read_at;
  bool stale = false;
  double tokens[5] = {NAN, NAN, NAN, NAN, NAN};  // input, output, cache_read, cache_creation, other
  double activity[4] = {NAN, NAN, NAN, NAN};     // lines_added, lines_removed, commits, sessions
  std::string share_src[4];
  double share_usd[4] = {NAN, NAN, NAN, NAN};
  std::vector<std::string> spark_models;
  std::vector<std::vector<double>> spark_usd;
  int spark_buckets = 0;
};

inline bool parse_overview(JsonObject env, OverviewRead &out) {
  using namespace answer;
  JsonObject root = env["data"];
  if (root.isNull()) return false;
  JsonObject spend = root["spend"];
  out.today = money(spend["today"]);
  out.week = money(spend["week"]);
  out.month = money(spend["month"]);
  out.rate = money(spend["rate_hour"]);
  out.read_at = root["read_at"] | "";
  out.stale = root["stale"] | false;
  JsonObject tokens = root["tokens"];
  const char *token_keys[4] = {"input", "output", "cache_read", "cache_creation"};
  JsonObject activity = root["activity"];
  const char *activity_keys[4] = {"lines_added", "lines_removed", "commits", "sessions"};
  for (int k = 0; k < 4; k++) {
    out.tokens[k] = tally(tokens[token_keys[k]]);
    out.activity[k] = tally(activity[activity_keys[k]]);
  }
  out.tokens[4] = tally(tokens["other"]);
  // The share bar's four segments: past four sources, the first three and the rest together as
  // "other", so each share is still of every source.
  JsonArray s_items = root["share"].as<JsonArray>();
  for (size_t i = 0; i < 4; i++) {
    out.share_src[i] = "";
    out.share_usd[i] = NAN;
  }
  size_t source = 0;
  for (JsonObject s : s_items) {
    double usd = money(s["usd"]);
    if (source < 4) {
      out.share_src[source] = plain_line(text(s["source"]));
      out.share_usd[source] = usd;
    } else {
      out.share_src[3] = "other";
      out.share_usd[3] += usd;
    }
    source++;
  }
  // spark: {start, bucket_seconds, models: [{model, usd: [float or null per bucket]}]}.
  out.spark_models.clear();
  out.spark_usd.clear();
  size_t buckets = 0;
  JsonArray series_in = root["spark"]["models"].as<JsonArray>();
  // Past SPARK_MAX_MODELS series, the last one kept is "other": the rest added together.
  bool folded = series_in.size() > SPARK_MAX_MODELS;
  for (JsonObject m : series_in) {
    if (m["usd"].as<JsonArray>().size() > SPARK_MAX_BUCKETS) return false;
    std::vector<double> series;
    JsonArray v_items = m["usd"];
    for (JsonVariant v : v_items) series.push_back(money(v));
    buckets = std::max(buckets, series.size());
    if (out.spark_usd.size() < SPARK_MAX_MODELS) {
      bool last = folded && out.spark_usd.size() == SPARK_MAX_MODELS - 1;
      out.spark_models.push_back(last ? "other" : text(m["model"]));
      out.spark_usd.push_back(series);
      continue;
    }
    std::vector<double> &other = out.spark_usd.back();
    if (other.size() < series.size()) other.resize(series.size(), 0.0);
    for (size_t b = 0; b < series.size(); b++) other[b] += series[b];
  }
  out.spark_buckets = (int)buckets;
  return true;
}

// GET /usage/sessions: at most SESSIONS_MAX sessions with SUBAGENTS_MAX subagents each; the rest
// are counted, so the page says how many it left off.
inline bool parse_sessions(JsonObject env, SessionsRead &out) {
  using namespace answer;
  JsonObject root = env["data"];
  if (root.isNull() || !root["sessions"].is<JsonArray>()) return false;
  out.read_at = text(root["read_at"]);
  out.stale = root["stale"] | false;
  out.context_read = !root["context_start"].isNull();
  out.sessions.clear();
  out.dropped = 0;
  JsonArray s_items = root["sessions"];
  for (JsonObject s : s_items) {
    if (out.sessions.size() >= SESSIONS_MAX) {
      out.dropped++;
      continue;
    }
    Session one;
    one.session_id = text(s["session_id"]);
    one.host = text(s["host"]);
    one.repo = text(s["repo"]);
    one.model = text(s["model"]);  // null: no main request seen yet
    one.last_seen = text(s["last_seen"]);
    one.usd = money(s["usd"]);
    one.context_tokens = tally(s["context_tokens"]);
    one.hook_ms = tally(s["hook_ms"]);
    JsonArray a_items = s["subagents"];
    for (JsonObject a : a_items) {
      if (one.subagents.size() >= SUBAGENTS_MAX) {
        one.subagents_dropped++;
        continue;
      }
      Subagent agent;
      agent.label = text(a["label"]);
      agent.model = text(a["model"]);
      agent.tokens = tally(a["tokens"]);
      agent.at = text(a["at"]);
      one.subagents.push_back(agent);
    }
    // Its agents' context over the hour: CONTEXT_AGENTS_MAX agents, a point a minute at most; a
    // point that is not [a minute 0..59, a whole k from 0 to 100,000,000 tokens] is left out.
    JsonArray c_items = s["context"];
    for (JsonObject c : c_items) {
      if (one.context.size() >= CONTEXT_AGENTS_MAX) break;
      AgentStrip strip;
      strip.label = text(c["label"]);
      strip.model = text(c["model"]);
      strip.main = c["main"] | false;
      JsonArray p_items = c["points"];
      for (JsonVariant p : p_items) {
        if (strip.points.size() >= (size_t)CONTEXT_MINUTES) break;
        JsonArray pair = p.as<JsonArray>();
        if (pair.size() != 2 || !pair[0].is<int>() || !pair[1].is<int>()) continue;
        int minute = pair[0].as<int>(), k = pair[1].as<int>();
        if (minute < 0 || minute >= CONTEXT_MINUTES || k < 0 || k > 100000) continue;
        strip.points.push_back({minute, k});
      }
      one.context.push_back(strip);
    }
    out.sessions.push_back(one);
  }
  return true;
}

// GET /usage/insights: each list held to INSIGHT_ROWS_MAX rows and the alerts to INSIGHT_ALERTS_MAX
// (the server sends at most 8 of each), each name and alert on one line (plain_line); a row with no
// name is left out.
inline bool parse_insights(JsonObject env, InsightsRead &out) {
  using namespace answer;
  JsonObject root = env["data"];
  if (root.isNull()) return false;
  const char *keys[4] = {"hooks", "tools", "agent_types", "skills"};
  for (const char *k : keys) {
    if (!root[k].is<JsonArray>()) return false;
  }
  std::vector<InsightRow> *lists[4] = {&out.hooks, &out.tools, &out.agents, &out.skills};
  for (int i = 0; i < 4; i++) {
    lists[i]->clear();
    JsonArray items = root[keys[i]];
    for (JsonObject o : items) {
      if (lists[i]->size() >= INSIGHT_ROWS_MAX) break;
      InsightRow r;
      r.name = plain_line(text(o["name"]));
      if (r.name.empty()) continue;
      r.runs = tally(i == 3 ? o["count"] : o["runs"]);
      r.total_ms = tally(o["total_ms"]);
      r.failed = tally(o["failed"]);
      r.p50_ms = tally(o["p50_ms"]);
      r.p90_ms = tally(o["p90_ms"]);
      r.hot = o["hot"] | false;
      lists[i]->push_back(r);
    }
  }
  out.compactions = tally(root["compactions"]);
  out.alerts.clear();
  JsonArray alerts = root["alerts"];
  for (JsonVariant a : alerts) {
    if (out.alerts.size() >= INSIGHT_ALERTS_MAX) break;
    std::string line = plain_line(text(a));
    if (!line.empty()) out.alerts.push_back(line);
  }
  out.read_at = text(root["read_at"]);
  out.stale = root["stale"] | false;
  out.read_once = true;
  return true;
}

// GET /usage/requests: at most REQUESTS_MAX, newest first as the server sends them.
inline bool parse_requests(JsonObject env, RequestsRead &out) {
  using namespace answer;
  JsonObject root = env["data"];
  if (root.isNull() || !root["requests"].is<JsonArray>()) return false;
  out.read_at = text(root["read_at"]);
  out.stale = root["stale"] | false;
  out.requests.clear();
  JsonArray r_items = root["requests"];
  for (JsonObject r : r_items) {
    if (out.requests.size() >= REQUESTS_MAX) break;
    Request q;
    q.at = text(r["at"]);
    q.model = text(r["model"]);
    q.host = text(r["host"]);
    q.repo = text(r["repo"]);
    q.usd = money(r["usd"]);
    q.output_tokens = tally(r["output_tokens"]);
    q.duration_ms = tally(r["duration_ms"]);
    q.context_tokens = tally(r["context_tokens"]);
    out.requests.push_back(q);
  }
  return true;
}

// GET /usage/breakdown?by=: at most BREAKDOWN_KEEP rows, largest first, the last one of a long split
// the rest together (`merged`, how many values it sums), as the server sends it or added up here; `by` is the split the answer is for (empty
// when it names none).
inline bool parse_breakdown(JsonObject env, BreakdownRead &out, std::string &by) {
  using namespace answer;
  JsonObject root = env["data"];
  if (root.isNull() || !root["rows"].is<JsonArray>()) return false;
  out.read_at = text(root["read_at"]);
  by = text(root["by"]);
  out.stale = root["stale"] | false;
  out.rows.clear();
  JsonArray r_items = root["rows"];
  for (JsonObject r : r_items) {
    double merged = tally(r["merged"]);
    BreakdownRow row = {text(r["label"]), money(r["usd"]), merged >= 1 && merged <= 1e6 ? (size_t)merged : 0};
    if (out.rows.size() < BREAKDOWN_KEEP) {
      out.rows.push_back(row);
      continue;
    }
    BreakdownRow &rest = out.rows.back();
    rest = {"other", rest.usd + row.usd, row_values(rest) + row_values(row)};
  }
  return true;
}

// GET /usage/today: each section (cache, latency, tools, code, hooks) the server could not read is
// null and marked unknown; at most TODAY_ROWS_MAX rows a section. The fields mean what the web
// page's view does (dashboard_view_service), as docs/API.md pins them: hit_percent 0-100 (null with
// no prompt tokens), cache_total the day over every model, tools ms the day's total run time.
inline bool parse_today(JsonObject env, TodayRead &out) {
  using namespace answer;
  JsonObject root = env["data"];
  if (root.isNull()) return false;
  out = TodayRead();
  out.read_at = text(root["read_at"]);
  out.stale = root["stale"] | false;

  out.cache_known = root["cache"].is<JsonArray>();
  JsonArray cache_items = root["cache"];
  for (JsonObject c : cache_items) {
    if (out.cache.size() >= TODAY_ROWS_MAX) break;
    out.cache.push_back({text(c["model"]), tally(c["read"]), percent(c["hit_percent"]), money(c["saved_usd"])});
  }
  JsonObject total = root["cache_total"];
  if (!total.isNull()) {
    out.cache_hit = percent(total["hit_percent"]);
    out.cache_saved = money(total["saved_usd"]);
  }

  out.latency_known = root["latency"].is<JsonArray>();
  JsonArray l_items = root["latency"];
  for (JsonObject l : l_items) {
    if (out.latency.size() >= TODAY_ROWS_MAX) break;
    out.latency.push_back({text(l["model"]), tally(l["requests"]), tally(l["ttft_ms"]["p50"]),
                           tally(l["ttft_ms"]["p95"]), tally(l["took_ms"]["p50"]), tally(l["took_ms"]["p95"])});
  }

  out.tools_known = root["tools"].is<JsonArray>();
  JsonArray u_items = root["tools"];
  for (JsonObject u : u_items) {
    if (out.tools.size() >= TODAY_ROWS_MAX) break;
    out.tools.push_back({text(u["tool"]), tally(u["ran"]), tally(u["rejected"]), tally(u["failed"]), tally(u["ms"]),
                         tally(u["slowest_ms"])});
  }

  out.code_known = root["code"].is<JsonArray>();
  JsonArray code_items = root["code"];
  for (JsonObject c : code_items) {
    if (out.code.size() >= TODAY_ROWS_MAX) break;
    out.code.push_back({text(c["repo"]), tally(c["lines_added"]), tally(c["lines_removed"]), tally(c["commits"])});
  }

  JsonObject hooks = root["hooks"];
  out.hooks_known = !hooks.isNull();
  if (out.hooks_known) {
    out.hook_runs = tally(hooks["runs"]);
    out.hook_ms = tally(hooks["ms"]);
  }
  return true;
}

// GET /usage/hosts?span=: at most HOSTS_MAX hosts (the rest counted), each band at most
// HOST_BUCKETS_MAX buckets (an answer past it is refused). A span the page does not know is drawn,
// and named, as 6 h (span_seconds).
inline bool parse_hosts(JsonObject env, HostsRead &out) {
  using namespace answer;
  JsonObject root = env["data"];
  if (root.isNull() || !root["hosts"].is<JsonArray>()) return false;
  bool sane = true;
  long long read_at = 0;
  const bool dated = iso_epoch(text(root["read_at"]), &read_at);
  auto band = [&](JsonVariant v) -> HostBand {
    HostBand b;
    if (!v.is<JsonObject>()) return b;
    JsonArray values = v["values"].as<JsonArray>();
    if (values.size() > HOST_BUCKETS_MAX) {
      sane = false;
      return b;
    }
    long long start = 0;
    if (!iso_epoch(text(v["start"]), &start)) return b;
    double bucket = tally(v["bucket_seconds"]);
    if (!(bucket >= 1)) return b;
    b.start = start;
    b.bucket = (long long)bucket;
    if (dated) b.since = figure_since(read_at, b.bucket);
    for (JsonVariant x : values) {
      double d = x.is<double>() ? x.as<double>() : NAN;
      b.values.push_back(std::isfinite(d) ? d : NAN);
    }
    return b;
  };
  out.read_at = text(root["read_at"]);
  out.stale = root["stale"] | false;
  std::string span = text(root["span"]);
  out.span = span.empty() || span_seconds(span) == span_seconds("6h") ? "6h" : span;
  out.hosts.clear();
  out.dropped = 0;
  JsonArray h_items = root["hosts"];
  for (JsonObject h : h_items) {
    if (out.hosts.size() >= HOSTS_MAX) {
      out.dropped++;
      continue;
    }
    Host one;
    one.host = text(h["host"]);
    one.reporting = h["reporting"] | true;  // a server that does not say: taken as on
    one.cores = tally(h["cores"]);
    one.mem_used_bytes = tally(h["mem_used_bytes"]);
    one.mem_total_bytes = tally(h["mem_total_bytes"]);
    one.cpu[0] = band(h["cpu"]["user"]);
    one.cpu[1] = band(h["cpu"]["system"]);
    one.cpu[2] = band(h["cpu"]["iowait"]);
    one.mem[0] = band(h["mem"]["used"]);
    one.mem[1] = band(h["mem"]["cache"]);
    one.swap = band(h["swap"]);
    if (!sane) return false;
    out.hosts.push_back(one);
  }
  return true;
}

// GET /usage/trends?…: the choices' charts and cards. The newest TREND_BARS_MAX bars and
// CALENDAR_DAYS_MAX days (the page says when a chart leaves older ones out), TREND_SERIES_MAX series,
// TREND_PULSE_MAX pulse rows and TREND_FILTER_VALUES_MAX values a filter. A series is {key, label,
// color} (color a palette key); a bare name is its own key and label, drawn in the next of
// m-1..m-5 until the answer names its colour. A bar's part the bar does not name is 0; one it names
// as null is unknown. The page's choices (range, measure, group, stack, filters) are the caller's.
inline bool parse_trends(JsonObject env, TrendsRead &out) {
  using namespace answer;
  JsonObject root = env["data"];
  if (root.isNull()) return false;
  bool usd = text(root["unit"]) != "count" && text(root["measure"]) != "tokens" && text(root["measure"]) != "sessions";
  auto figure = [&](JsonVariant v) -> double { return usd ? money(v) : tally(v); };
  out.read_at = text(root["read_at"]);
  out.stale = root["stale"] | false;
  out.unit = usd ? "usd" : "count";
  out.first = text(root["range"]["start"]);
  out.last = text(root["range"]["end"]);
  out.days = root["range"]["days"] | 0;

  const char *card_keys[TREND_CARDS] = {"spend",   "tokens", "sessions", "lines_added",
                                        "commits", "cache_hit_percent", "cache_saved_usd"};
  for (int i = 0; i < TREND_CARDS; i++) {
    JsonObject c = root["cards"][card_keys[i]];
    if (c.isNull()) continue;
    // The cache hit rate is a percent, held to 0-100; every other figure as signed_figure reads it.
    out.cards[i].value = i == 5 ? percent(c["value"]) : signed_figure(c["value"]);
    out.cards[i].previous = i == 5 ? percent(c["previous"]) : signed_figure(c["previous"]);
    out.cards[i].change = signed_figure(c["change_percent"]);
    out.cards[i].compared = !c["previous"].isNull();
  }
  // The values each filter can offer (`filter_values` {dimension: [value]}), most spent first,
  // each shown and sent back as it is, each as long as the API keeps.
  JsonObject offered = root["filter_values"];
  for (JsonPair kv : offered) {
    std::string dimension = kv.key().c_str();
    if (!filter_dimension(dimension)) continue;
    std::vector<std::string> &values = out.options[dimension];
    for (JsonVariant v : kv.value().as<JsonArray>()) {
      if (values.size() >= TREND_FILTER_VALUES_MAX) break;
      std::string value = text(v);
      if (!value.empty() && value.size() <= TREND_FILTER_VALUE_CHARS) values.push_back(value);
    }
  }
  out.run_rate = signed_figure(root["run_rate"]);
  JsonArray p_items = root["pulse"];
  for (JsonObject p : p_items) {
    if (out.pulse.size() >= TREND_PULSE_MAX) break;
    TrendPulse row;
    row.label = text(p["label"]);
    for (int i = 0; i < TREND_CARDS; i++) {
      JsonObject c = p["cards"][card_keys[i]];
      if (c.isNull()) continue;
      row.cards[i].value = i == 5 ? percent(c["value"]) : signed_figure(c["value"]);
      row.cards[i].previous = i == 5 ? percent(c["previous"]) : signed_figure(c["previous"]);
      row.cards[i].change = signed_figure(c["change_percent"]);
      row.cards[i].compared = !c["previous"].isNull();
    }
    out.pulse.push_back(row);
  }

  int fallback = 0;
  JsonArray s_items = root["series"];
  for (JsonVariant s : s_items) {
    if (out.series.size() >= TREND_SERIES_MAX) break;
    TrendSeries one;
    if (s.is<const char *>()) {
      one.key = one.label = s.as<std::string>();
    } else {
      one.key = text(s["key"]);
      one.label = text(s["label"]);
      one.colour = text(s["color"]);
      if (one.label.empty()) one.label = one.key;
    }
    if (one.colour.empty()) one.colour = one.key == "other" ? "m-5" : "m-" + std::to_string(fallback++ % 4 + 1);
    out.series.push_back(one);
  }

  JsonArray bars = root["bars"].as<JsonArray>();
  size_t older = bars.size() > TREND_BARS_MAX ? bars.size() - TREND_BARS_MAX : 0;
  out.bars_cut = older > 0;
  size_t at = 0;
  for (JsonObject b : bars) {
    if (at++ < older) continue;
    TrendBar bar;
    bar.start = text(b["start"]);
    bar.total = figure(b["total"]);
    bar.partial = b["partial"] | false;
    JsonObject parts = b["parts"];
    for (const TrendSeries &s : out.series) {
      bool named = false;
      for (JsonPair kv : parts) named = named || s.key == kv.key().c_str();
      bar.parts.push_back(named ? figure(parts[s.key]) : 0.0);
    }
    out.bars.push_back(bar);
  }
  JsonArray avg = root["avg7"].as<JsonArray>();
  if (avg.size() == bars.size()) {
    at = 0;
    for (JsonVariant v : avg) {
      if (at++ >= older) out.avg7.push_back(figure(v));
    }
  }
  out.line_label = text(root["line_label"]);
  if (out.line_label.empty() && !out.avg7.empty()) out.line_label = "7-day average";

  out.hours_note = text(root["hour_week_note"]);
  JsonArray week = root["hour_week"]["values"].as<JsonArray>();
  if (week.size() == 7) {
    out.hours_known = true;
    int d = 0;
    for (JsonArray hours : week) {
      int h = 0;
      for (JsonVariant v : hours) {
        if (h < 24) {
          double x = v.is<double>() ? v.as<double>() : NAN;
          out.hour_week[d][h] = sane_usd(x) ? x : NAN;
        }
        h++;
      }
      d++;
    }
  }

  JsonArray days = root["calendar"]["days"].as<JsonArray>();
  older = days.size() > CALENDAR_DAYS_MAX ? days.size() - CALENDAR_DAYS_MAX : 0;
  at = 0;
  for (JsonObject day : days) {
    if (at++ < older) continue;
    TrendDay one;
    one.date = text(day["date"]);
    one.value = figure(day["value"]);
    one.has_data = day["has_data"].isNull() ? !day["value"].isNull() : (bool)(day["has_data"] | true);
    out.calendar.push_back(one);
  }
  return true;
}

// GET /usage/trends?range=30d (MONTH): the 30 daily bars, the "this month" pulse row against the
// same days last month, and the run rate. At most MONTH_BARS_MAX bars (past it, refused).
inline bool parse_month(JsonObject env, MonthRead &out) {
  using namespace answer;
  JsonObject root = env["data"];
  if (root.isNull()) return false;
  out.read_at = text(root["read_at"]);
  out.stale = root["stale"] | false;
  out.first = text(root["range"]["start"]);
  out.last = text(root["range"]["end"]);
  out.days = root["range"]["days"] | 0;
  out.run_rate = money(root["run_rate"]);
  JsonArray p_items = root["pulse"];
  for (JsonObject p : p_items) {
    if (text(p["label"]) != "this month") continue;
    JsonObject spend = p["cards"]["spend"];
    out.month = money(spend["value"]);
    out.previous = money(spend["previous"]);
    out.change = signed_figure(spend["change_percent"]);
    out.month_start = text(p["start"]);
    out.month_end = text(p["end"]);
    out.previous_start = text(p["previous_start"]);
    out.previous_end = text(p["previous_end"]);
  }
  JsonArray bars = root["bars"].as<JsonArray>();
  if (bars.size() > MONTH_BARS_MAX) return false;
  out.bars.clear();
  for (JsonObject b : bars) {
    MonthBar bar;
    bar.start = text(b["start"]);
    bar.total = money(b["total"]);
    bar.partial = b["partial"] | false;
    out.bars.push_back(bar);
  }
  return true;
}

}  // namespace luxtokens_ui
