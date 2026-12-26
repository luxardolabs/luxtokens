// answers.h: each usage answer's parser, run on the shapes docs/API.md pins and on what a server can
// send past them: unknown figures (null, strings, past the sane bound) are NaN, lists are held to
// the page's caps (the rest counted where the page says so), and an answer past a hard cap is
// refused. Run with `make unit` (ArduinoJson from the simulator build). `make dev-check` runs the
// same parsers on dev's real answers.
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <string>

#include "../common/d1001/answers.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(bool ok, const char *what) {
  if (!ok) {
    std::printf("FAIL %s\n", what);
    failures++;
  }
}

static bool near(double a, double b) { return std::fabs(a - b) < 1e-9; }

// Parses `json` and hands its root object to `run`; false when it is not JSON.
template <typename F> static bool with(const std::string &json, F run) {
  JsonDocument doc;
  if (deserializeJson(doc, json)) return false;
  return run(doc.as<JsonObject>());
}

// The longest answer a fetch script reads, from the script itself; 0 when it names none.
static size_t bytes_read(const std::string &script) {
  std::ifstream in("common/d1001/" + script);
  std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  const std::string after = "read_string(\"api_key\"), ";
  size_t at = text.find(after);
  return at == std::string::npos ? 0 : std::strtoul(text.c_str() + at + after.size(), nullptr, 10);
}

static std::string repeat(const std::string &item, size_t n) {
  std::string out;
  for (size_t i = 0; i < n; i++) out += (i ? "," : "") + item;
  return out;
}

static void overview() {
  OverviewRead r;
  std::string body = R"({"data": {"read_at": "2026-12-07T22:53:51Z", "stale": false, "config_version": "35438bcce10e4025",
    "spend": {"today": 12.5, "week": null, "month": "lots", "rate_hour": 1e99},
    "tokens": {"input": 10, "output": 20, "cache_read": 30, "cache_creation": 40},
    "activity": {"lines_added": 5, "lines_removed": 1, "commits": 2, "sessions": 3},
    "share": [{"source": "cli", "usd": 7.25}],
    "spark": {"models": [{"model": "claude-opus-5-5", "usd": [1.0, null, 2.0]}]}}})";
  bool ok = with(body, [&](JsonObject env) {
    expect(answer_config_version(env) == "35438bcce10e4025", "overview: the config version is read");
    return parse_overview(env, r);
  });
  expect(ok, "overview: read");
  expect(near(r.today, 12.5), "overview: today's spend");
  expect(std::isnan(r.week) && std::isnan(r.month) && std::isnan(r.rate), "overview: null, text and 1e99 unknown");
  expect(near(r.tokens[3], 40) && near(r.activity[3], 3), "overview: tokens and activity in order");
  expect(r.share_src[0] == "cli" && near(r.share_usd[0], 7.25), "overview: the share");
  expect(r.share_src[1].empty() && std::isnan(r.share_usd[3]), "overview: the share's missing slots empty");
  expect(r.spark_buckets == 3 && std::isnan(r.spark_usd[0][1]), "overview: the spark, a null bucket unknown");

  expect(std::isnan(r.tokens[4]), "overview: no other tokens named, unknown");

  // Past SPARK_MAX_MODELS series the rest are added into one "other": nothing is left out.
  std::string many = R"({"data": {"tokens": {"other": 1200}, "spark": {"models": [)" +
                     repeat(R"({"model": "m", "usd": [1, 2]})", SPARK_MAX_MODELS + 3) + "]}}}";
  expect(with(many, [&](JsonObject env) { return parse_overview(env, r); }), "overview: more spark models than are kept: read");
  expect(r.spark_models.size() == SPARK_MAX_MODELS && r.spark_models.back() == "other", "overview: ... the last is other");
  expect(near(r.spark_usd.back()[0], 4) && near(r.spark_usd.back()[1], 8), "overview: ... which adds the rest");
  expect(near(r.tokens[4], 1200), "overview: tokens of another type");

  // Past four sources, the fourth segment is the rest together: every share is of every source.
  std::string sources = R"({"data": {"share": [{"source": "main", "usd": 50}, )" +
                        repeat(R"({"source": "agent", "usd": 10})", 5) + "]}}";
  expect(with(sources, [&](JsonObject env) { return parse_overview(env, r); }), "overview: six sources read");
  expect(r.share_src[3] == "other" && near(r.share_usd[3], 30), "overview: the fourth is the rest");
  expect(near(shares({r.share_usd[0], r.share_usd[1], r.share_usd[2], r.share_usd[3]})[0], 50), "overview: main is 50 of 100");
  expect(!with(R"({"error": "nope"})", [&](JsonObject env) { return parse_overview(env, r); }), "overview: no data refused");
  expect(with(R"({"error": "nope"})", [&](JsonObject env) { return answer_config_version(env).empty(); }),
         "no data: no config version");
}

static void sessions() {
  SessionsRead r;
  std::string agent = R"({"label": "Explore", "model": "claude-haiku-5-5", "tokens": 900, "at": "2026-12-07T22:50:00Z"})";
  std::string one = R"({"session_id": "s1", "host": "host10", "repo": "luxtokens", "model": null, "last_seen": "2026-12-07T22:52:00Z",
    "usd": 3.5, "context_tokens": 120000, "hook_ms": "x", "subagents": [)" + repeat(agent, SUBAGENTS_MAX + 2) + "]}";
  std::string body = R"({"data": {"read_at": "t", "stale": true, "sessions": [)" + repeat(one, SESSIONS_MAX + 3) + "]}}";
  expect(with(body, [&](JsonObject env) { return parse_sessions(env, r); }), "sessions: read");
  expect(r.sessions.size() == SESSIONS_MAX && r.dropped == 3, "sessions: held to SESSIONS_MAX, the rest counted");
  expect(r.stale && r.read_at == "t", "sessions: stale and read_at");
  const Session &s = r.sessions[0];
  expect(s.model.empty() && near(s.usd, 3.5) && std::isnan(s.hook_ms), "sessions: null model empty, text figure unknown");
  expect(s.subagents.size() == SUBAGENTS_MAX && s.subagents_dropped == 2, "sessions: subagents held, the rest counted");
  expect(s.subagents[0].label == "Explore" && near(s.subagents[0].tokens, 900), "sessions: a subagent");
  expect(!with(R"({"data": {"sessions": null}})", [&](JsonObject env) { return parse_sessions(env, r); }),
         "sessions: no list refused");
  expect(!r.context_read && s.context.empty(), "sessions: no context_start, no hour read");

  // Each agent's context over the hour (docs/API.md context_start, context).
  std::string strip = R"({"label": "Explore", "model": "claude-haiku-5-5", "main": false, "points": [[0, 12], [5, 40]]})";
  std::string many_points = "[";
  for (int m = 0; m < CONTEXT_MINUTES + 5; m++) many_points += (m ? "," : "") + std::string("[1, 2]");
  many_points += "]";
  std::string ctx_body = R"({"data": {"read_at": "t", "context_start": "2026-12-07T21:53:00Z", "context_step_seconds": 60,
    "sessions": [{"session_id": "s1", "subagents": [], "context": [
      {"label": "main", "main": true, "points": [[0, 120], [59, 412], [60, 9], [-1, 9], [3, -4], [4, 2.5], [5, "9"], [6], [7, 100001], [8, 100000]]},
      )" + strip + "," + strip + "," + strip + "," + strip + R"(,
      {"label": "long", "main": false, "points": )" + many_points + R"(}]}]}})";
  expect(with(ctx_body, [&](JsonObject env) { return parse_sessions(env, r); }), "sessions: read with context");
  expect(r.context_read, "sessions: context_start read");
  const Session &c = r.sessions[0];
  expect(c.context.size() == CONTEXT_AGENTS_MAX, "sessions: context held to CONTEXT_AGENTS_MAX agents");
  expect(c.context[0].main && c.context[0].label == "main", "sessions: the main agent's strip");
  expect(c.context[0].points.size() == 3 && c.context[0].points[1] == std::make_pair(59, 412) &&
             c.context[0].points[2] == std::make_pair(8, 100000),
         "sessions: points outside a minute 0..59 and a whole k up to 100,000 left out");
  expect(!c.context[1].main && c.context[1].points.size() == 2 && c.context[1].model == "claude-haiku-5-5",
         "sessions: a subagent's strip, with its model");
  expect(c.context[0].model.empty(), "sessions: a strip with no model reads as none");
  std::string long_body = R"({"data": {"sessions": [{"session_id": "s1", "context": [{"label": "long", "points": )" +
                          many_points + "}]}]}}";
  expect(with(long_body, [&](JsonObject env) { return parse_sessions(env, r); }) &&
             r.sessions[0].context[0].points.size() == (size_t)CONTEXT_MINUTES,
         "sessions: a strip held to CONTEXT_MINUTES points");
  expect(with(R"({"data": {"context_start": null, "sessions": [{"session_id": "s1", "context": "x"}]}})",
              [&](JsonObject env) { return parse_sessions(env, r); }) &&
             !r.context_read && r.sessions[0].context.empty(),
         "sessions: a null context_start and a context that is not a list read as none");

  // GET /usage/insights (docs/API.md).
  InsightsRead in;
  std::string hook = R"({"name": "PreToolUse:Bash", "runs": 12526, "total_ms": 43800000.5, "p50_ms": 120, "p90_ms": null, "hot": true})";
  std::string ins = R"({"data": {"read_at": "t", "stale": false, "config_version": "v",
    "hooks": [)" + repeat(hook, INSIGHT_ROWS_MAX + 2) + R"(, {"name": null, "runs": 1}],
    "tools": [{"name": "Bash", "runs": 4000, "failed": 12, "p50_ms": 80, "p90_ms": 900, "hot": false}],
    "agent_types": [{"name": "Explore", "runs": 30, "p50_ms": 41000, "p90_ms": 90000}],
    "skills": [{"name": "wrap-up", "count": 7}, {"name": "", "count": 2}],
    "compactions": 12, "alerts": ["hook slow", 5, "tool failing", "a", "b", "c", "d", "e", "f", "g"]}})";
  expect(with(ins, [&](JsonObject env) { return parse_insights(env, in); }), "insights: read");
  expect(in.read_once && in.read_at == "t" && !in.stale, "insights: read_at and stale");
  expect(in.hooks.size() == INSIGHT_ROWS_MAX, "insights: a list held to INSIGHT_ROWS_MAX");
  expect(in.hooks[0].name == "PreToolUse:Bash" && near(in.hooks[0].runs, 12526) && near(in.hooks[0].total_ms, 43800000.5) &&
             near(in.hooks[0].p50_ms, 120) && std::isnan(in.hooks[0].p90_ms) && in.hooks[0].hot,
         "insights: a hook, its untimed slow run unknown");
  expect(in.tools.size() == 1 && near(in.tools[0].failed, 12) && !in.tools[0].hot, "insights: a tool");
  expect(in.agents.size() == 1 && near(in.agents[0].p50_ms, 41000), "insights: a subagent type");
  expect(in.skills.size() == 1 && near(in.skills[0].runs, 7), "insights: a skill's count, a nameless one left out");
  expect(near(in.compactions, 12), "insights: compactions");
  expect(in.alerts.size() == INSIGHT_ALERTS_MAX && in.alerts[0] == "hook slow" && in.alerts[1] == "tool failing",
         "insights: alert lines held, one that is not text left out");
  InsightsRead broken;
  expect(with(R"({"data": {"hooks": [{"name": "a\nb", "runs": 1}], "tools": [{"name": "c\td"}], "agent_types": [], "skills": [],
                "alerts": ["hook a\nb: slow"]}})",
              [&](JsonObject env) { return parse_insights(env, broken); }) &&
             broken.hooks[0].name == "a b" && broken.tools[0].name == "c d" && broken.alerts[0] == "hook a b: slow",
         "insights: a name or an alert line with a newline stays on one line");
  expect(!with(R"({"data": {"hooks": [], "tools": [], "agent_types": []}})", [&](JsonObject env) { return parse_insights(env, in); }),
         "insights: a missing list refused");
  expect(in.hooks.size() == INSIGHT_ROWS_MAX, "insights: a refused answer leaves the last read");
  expect(!with(R"({"error": "x"})", [&](JsonObject env) { return parse_insights(env, in); }), "insights: no data refused");
}

static void requests() {
  RequestsRead r;
  std::string one = R"({"at": "a", "model": "claude-opus-5-5", "host": "h", "repo": "r", "usd": 0.25, "output_tokens": 800,
    "duration_ms": 4100, "context_tokens": null})";
  std::string body = R"({"data": {"requests": [)" + repeat(one, REQUESTS_MAX + 5) + "]}}";
  expect(with(body, [&](JsonObject env) { return parse_requests(env, r); }), "requests: read");
  expect(r.requests.size() == REQUESTS_MAX, "requests: held to REQUESTS_MAX");
  expect(near(r.requests[0].usd, 0.25) && std::isnan(r.requests[0].context_tokens), "requests: figures, null unknown");
  expect(!with(R"({"data": {}})", [&](JsonObject env) { return parse_requests(env, r); }), "requests: no list refused");
}

static void breakdown() {
  BreakdownRead r;
  std::string by;
  std::string body = R"J({"data": {"by": "user", "rows": [{"label": "(none)", "usd": 4.5}, {"label": "x", "usd": null, "merged": 0}, )J" +
                     repeat(R"({"label": "y", "usd": 1})", BREAKDOWN_KEEP) + "]}}";
  expect(with(body, [&](JsonObject env) { return parse_breakdown(env, r, by); }), "breakdown: read");
  expect(by == "user", "breakdown: the split it answers for");
  expect(r.rows.size() == BREAKDOWN_KEEP, "breakdown: held to BREAKDOWN_KEEP");
  expect(r.rows.back().merged == 3 && near(r.rows.back().usd, 3), "breakdown: ... the last adds up the rest");
  expect(r.rows[0].label == "(none)" && near(r.rows[0].usd, 4.5) && std::isnan(r.rows[1].usd), "breakdown: rows, null unknown");
  expect(r.rows[1].merged == 0, "breakdown: a value's own row merges none");
  expect(with(R"({"data": {"by": "repo", "rows": [{"label": "a", "usd": 9}, {"label": "other", "usd": 12, "merged": 101}]}})",
              [&](JsonObject env) { return parse_breakdown(env, r, by); }) && r.rows[1].merged == 101, "breakdown: the merged row");
}

static void today() {
  TodayRead r;
  std::string body = R"({"data": {"cache": [{"model": "m", "read": 10, "hit_percent": 140, "saved_usd": 2}],
    "cache_total": {"hit_percent": 62.5, "saved_usd": 9}, "latency": null,
    "tools": [{"tool": "Bash", "ran": 4, "rejected": 0, "failed": 1, "ms": 900, "slowest_ms": 400}],
    "code": [], "hooks": {"runs": 12, "ms": 340}}})";
  expect(with(body, [&](JsonObject env) { return parse_today(env, r); }), "today: read");
  expect(r.cache_known && std::isnan(r.cache[0].hit_percent), "today: a percent past 100 unknown");
  expect(near(r.cache_hit, 62.5) && near(r.cache_saved, 9), "today: the day's cache total");
  expect(!r.latency_known && r.latency.empty(), "today: a null section unknown");
  expect(r.tools_known && r.tools[0].tool == "Bash" && near(r.tools[0].failed, 1), "today: tools");
  expect(r.code_known && r.code.empty(), "today: an empty section known and empty");
  expect(r.hooks_known && near(r.hook_runs, 12), "today: hooks");
}

static void hosts() {
  HostsRead r;
  std::string band = R"({"start": "2026-12-07T16:00:00Z", "bucket_seconds": 60, "values": [1.5, null, 3]})";
  std::string host = R"({"host": "host10", "cores": 16, "mem_used_bytes": 1e9, "mem_total_bytes": 4e9,
    "cpu": {"user": )" + band + R"(, "system": null, "iowait": )" + band + R"(}, "mem": {"used": )" + band +
                     R"(, "cache": )" + band + R"(}, "swap": )" + band + "}";
  std::string body = R"({"data": {"span": "fortnight", "hosts": [)" + repeat(host, HOSTS_MAX + 1) + "]}}";
  expect(with(body, [&](JsonObject env) { return parse_hosts(env, r); }), "hosts: read");
  expect(r.span == "6h", "hosts: a span the page does not know is 6h");
  expect(r.hosts.size() == HOSTS_MAX && r.dropped == 1, "hosts: held to HOSTS_MAX, the rest counted");
  expect(r.hosts[0].cpu[0].bucket == 60 && std::isnan(r.hosts[0].cpu[0].values[1]), "hosts: a band, a null bucket unknown");
  expect(r.hosts[0].cpu[1].values.empty(), "hosts: a null band empty");
  HostsRead dated;
  expect(with(R"({"data": {"read_at": "2026-12-04T17:45:00Z", "hosts": [{"host": "a",
      "cpu": {"user": {"start": "2026-12-04T17:00:00Z", "bucket_seconds": 300, "values": [50, null, null]}},
      "mem": {"used": {"start": "2026-12-04T17:00:00Z", "bucket_seconds": 300, "values": [1,2,3,4,5,6,7]}}}]}})",
              [&](JsonObject o) { return parse_hosts(o, dated); }) &&
             cpu_figure(dated.hosts[0]) == "–" && mem_figure(dated.hosts[0]) == "7%",
         "hosts: a cpu 45 minutes old at the read is no figure, its memory 15 minutes old is");
  expect(r.hosts[0].reporting, "hosts: on when the server does not say");
  expect(with(R"({"data": {"hosts": [{"host": "a", "reporting": false}, {"host": "b", "reporting": true}, {"host": "c", "reporting": null}]}})",
              [&](JsonObject env) { return parse_hosts(env, r); }) &&
             !r.hosts[0].reporting && r.hosts[1].reporting && r.hosts[2].reporting,
         "hosts: off only when the server says so");

  std::string wide = R"({"start": "2026-12-07T16:00:00Z", "bucket_seconds": 60, "values": [)" + repeat("1", HOST_BUCKETS_MAX + 1) + "]}";
  std::string refused = R"({"data": {"hosts": [{"host": "h", "swap": )" + wide + "}]}}";
  expect(!with(refused, [&](JsonObject env) { return parse_hosts(env, r); }), "hosts: a band past HOST_BUCKETS_MAX refused");
  expect(with(R"({"data": {"span": "24h", "hosts": []}})", [&](JsonObject env) { return parse_hosts(env, r); }) && r.span == "24h",
         "hosts: a known span kept");
}

static void trends() {
  TrendsRead r;
  std::string body = R"({"data": {"unit": "usd", "range": {"start": "2026-11-08", "end": "2026-12-07", "days": 30},
    "cards": {"spend": {"value": 100, "previous": null, "change_percent": -100},
              "cache_hit_percent": {"value": 93.5, "previous": 91.25, "change_percent": 2.5},
              "cache_saved_usd": {"value": null, "previous": 12.5, "change_percent": null}},
    "filter_values": {"repo": ["luxtokens", ""], "planet": ["mars"]},
    "pulse": [{"label": "this month", "cards": {"spend": {"value": 5, "previous": 4, "change_percent": 25},
                                               "cache_saved_usd": {"value": 7.5, "previous": 6, "change_percent": 25}}}],
    "series": ["opus", {"key": "other", "label": ""}, {"key": "k", "label": "K", "color": "m-3"}],
    "bars": [{"start": "2026-12-06", "total": 9, "parts": {"opus": 4, "k": null}},
             {"start": "2026-12-07", "total": 2, "partial": true, "parts": {}}],
    "avg7": [null, 3.5], "hour_week": {"values": [[1],[2],[3],[4],[5],[6],[7]]},
    "calendar": {"days": [{"date": "2026-12-07", "value": null}, {"date": "2026-12-06", "value": 0, "has_data": false}]}}})";
  expect(with(body, [&](JsonObject env) { return parse_trends(env, r); }), "trends: read");
  expect(r.unit == "usd" && r.days == 30, "trends: unit and range");
  expect(near(r.cards[0].value, 100) && near(r.cards[0].change, -100) && !r.cards[0].compared,
         "trends: a card, a negative change kept, no previous not compared");
  expect(r.options["repo"].size() == 1 && r.options.count("planet") == 0, "trends: filter values, unknown dimension dropped");
  expect(r.pulse.size() == 1 && near(r.pulse[0].cards[0].change, 25), "trends: pulse");
  expect(near(r.cards[5].value, 93.5) && near(r.cards[5].previous, 91.25) && r.cards[5].compared,
         "trends: the cache hit rate card");
  expect(std::isnan(r.cards[6].value) && r.cards[6].compared, "trends: what caching saved, unknown this period");
  TrendsRead past;
  expect(with(R"({"data": {"cards": {"cache_hit_percent": {"value": 140, "previous": -2, "change_percent": 9}}}})",
              [&](JsonObject env) { return parse_trends(env, past); }) &&
             std::isnan(past.cards[5].value) && std::isnan(past.cards[5].previous),
         "trends: a hit rate past 0-100 unknown");
  expect(near(r.pulse[0].cards[6].value, 7.5) && std::isnan(r.pulse[0].cards[5].value),
         "trends: the cache's pulse figures, one not sent unknown");
  expect(r.series.size() == 3 && r.series[0].colour == "m-1" && r.series[1].colour == "m-5" && r.series[1].label == "other" &&
             r.series[2].colour == "m-3",
         "trends: series keys, labels and colours");
  expect(near(r.bars[0].parts[0], 4) && near(r.bars[0].parts[1], 0) && std::isnan(r.bars[0].parts[2]),
         "trends: a part named, unnamed (0) and null (unknown)");
  expect(r.bars[1].partial, "trends: the filling bar");
  expect(r.avg7.size() == 2 && std::isnan(r.avg7[0]) && r.line_label == "7-day average", "trends: the average line");
  expect(r.hours_known && near(r.hour_week[6][0], 7), "trends: the hour map");
  expect(!r.calendar[0].has_data && !r.calendar[1].has_data, "trends: calendar days without data");

  TrendsRead unsent;
  expect(with(R"({"data": {"hour_week": null, "hour_week_note": "The hours cannot show this filter."}})",
              [&](JsonObject env) { return parse_trends(env, unsent); }) &&
             !unsent.hours_known && unsent.hours_note == "The hours cannot show this filter." && r.hours_note.empty(),
         "trends: no hour map, and why");

  TrendsRead c;
  expect(with(R"({"data": {"measure": "tokens", "bars": [{"total": 2e9}]}})", [&](JsonObject env) { return parse_trends(env, c); }),
         "trends: tokens read");
  expect(c.unit == "count" && near(c.bars[0].total, 2e9), "trends: a count past MAX_USD kept as a count");

  // More bars and days than are drawn: the newest are kept, each with its own average, and said so.
  TrendsRead big;
  std::string bars, avg, days;
  const size_t n = CALENDAR_DAYS_MAX + 30;
  for (size_t i = 0; i < n; i++) {
    int y, m, d;
    civil(20000 + (long long)i, &y, &m, &d);
    char day[16];
    std::snprintf(day, sizeof(day), "%04d-%02d-%02d", y % 10000, m % 100, d % 100);
    std::string sep = i ? "," : "";
    bars += sep + "{\"start\": \"" + day + "\", \"total\": " + std::to_string(i) + "}";
    avg += sep + std::to_string(i);
    days += sep + "{\"date\": \"" + day + "\", \"value\": " + std::to_string(i) + "}";
  }
  // Two years of days in the server's most series (six named and other), every figure at full length.
  std::string two_years, parts;
  for (int s = 0; s < 7; s++) parts += std::string(s ? "," : "") + "\"luxrepo-" + std::to_string(s) + "\":12.345678901234567";
  for (int day = 0; day < 730; day++) {
    two_years += "{\"start\":\"2026-11-20\",\"total\":123.45678901234567,\"parts\":{" + parts + "},\"partial\":false},";
    if (day < 371) two_years += "{\"date\":\"2026-11-20\",\"value\":123.45678901234567,\"has_data\":true},";
    two_years += "123.45678901234567,";
  }
  std::printf("answers: two years of trends are %zu bytes\n", two_years.size());
  expect(two_years.size() + 4096 < bytes_read("fetch_trends.yaml"), "trends: two years of days are within the bytes read");
  std::string bucket = "12.345678901234567, ";
  expect(SPARK_MAX_MODELS * 73 * bucket.size() + 2048 < bytes_read("fetch_overview.yaml"), "overview: every family it keeps is within the bytes read");

  std::string long_range = "{\"data\": {\"bars\": [" + bars + "], \"avg7\": [" + avg + "], \"calendar\": {\"days\": [" + days + "]}}}";
  expect(with(long_range, [&](JsonObject env) { return parse_trends(env, big); }), "trends: a range past the most drawn: read");
  expect(big.bars.size() == TREND_BARS_MAX && near(big.bars.back().total, (double)(n - 1)), "trends: ... the newest bars");
  expect(big.avg7.size() == TREND_BARS_MAX && near(big.avg7[0], big.bars[0].total), "trends: ... each with its own average");
  expect(big.calendar.size() == CALENDAR_DAYS_MAX && calendar_valid(big.calendar), "trends: ... a calendar that is drawn");
  expect(chart_title(big) == "spend per day · newest 400", "trends: ... and the title says so");
  big.bars_cut = false;
  big.days = (int)n;
  expect(chart_title(big) == "spend per day · newest 400", "trends: ... and when the server left them out");
  big.days = (int)TREND_BARS_MAX;
  expect(chart_title(big) == "spend per day", "trends: a range drawn whole says nothing");
}

static void month() {
  MonthRead r;
  std::string body = R"({"data": {"range": {"start": "2026-11-08", "end": "2026-12-07", "days": 30}, "run_rate": 3000,
    "pulse": [{"label": "this week"}, {"label": "this month", "start": "2026-12-01", "end": "2026-12-07",
      "previous_start": "2026-11-01", "previous_end": "2026-11-07",
      "cards": {"spend": {"value": 700, "previous": 0, "change_percent": -100}}}],
    "bars": [{"start": "2026-12-07", "total": 40, "partial": true}]}})";
  expect(with(body, [&](JsonObject env) { return parse_month(env, r); }), "month: read");
  expect(near(r.month, 700) && near(r.previous, 0) && near(r.change, -100), "month: this month's pulse row");
  expect(r.previous_start == "2026-11-01" && near(r.run_rate, 3000), "month: its days and the run rate");
  expect(r.bars.size() == 1 && r.bars[0].partial, "month: the bars");
  std::string too_many = R"({"data": {"bars": [)" + repeat("{}", MONTH_BARS_MAX + 1) + "]}}";
  expect(!with(too_many, [&](JsonObject env) { return parse_month(env, r); }), "month: bars past MONTH_BARS_MAX refused");
}

int main() {
  overview();
  sessions();
  requests();
  breakdown();
  today();
  hosts();
  trends();
  month();
  if (failures) {
    std::printf("test_answers: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("answers: all passed\n");
  return 0;
}
