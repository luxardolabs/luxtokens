// sessions_view.h builds ACTIVE NOW's rows and a session's detail as the web page's "active now"
// section does (dashboard_view_service._active). Run with `make unit`.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/sessions_view.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

static void expect_n(long long got, long long want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %lld, want %lld\n", what, got, want);
    failures++;
  }
}

// 2026-12-04T17:45:21Z, the read's time.
static const long long NOW = 1796406321LL;

static Session session(const std::string &id, const std::string &model, double ctx, size_t agents) {
  Session s;
  s.session_id = id;
  s.host = "host10.example.net";
  s.repo = "luxtokens";
  s.model = model;
  s.last_seen = "2026-12-04T17:44:45Z";
  s.usd = 12.5;
  s.context_tokens = ctx;
  s.hook_ms = 6100;
  for (size_t i = 0; i < agents; i++) {
    Subagent a;
    a.label = "agent " + std::to_string(i);
    a.model = "claude-haiku-5-5";
    a.tokens = 93600;
    a.at = "2026-12-04T17:40:21Z";
    s.subagents.push_back(a);
  }
  return s;
}

int main() {
  clock_12h() = false;  // the 24h form; test_usage_format checks the 12h one too
  // A session's row, then its subagents' rows under it.
  std::vector<Session> one = {session("a1b2c3d4-e5f6", "claude-opus-5-5", 851000, 2)};
  auto rows = active_rows(one, 0, NOW, 20);
  expect_n(rows.size(), 3, "a session and its two subagents");
  expect(rows[0].host, "host10", "host short");
  expect(rows[0].id, "a1b2…", "session's first four characters");
  expect(rows[0].model, "opus-5-5", "model name");
  expect_n(rows[0].model_colour, 1, "opus colour");
  expect(rows[0].seen, "36s", "seen, from the read's time");
  expect(rows[0].context, "851.0k", "context");
  expect_n(rows[0].context_hot, 1, "851k is past the warning");
  expect(rows[0].hooks, "6.1s", "hooks");
  expect(rows[0].cost, "$12.50", "cost");
  expect_n(rows[1].sub, 1, "subagent row");
  expect_n(rows[1].session, 0, "subagent row taps its session");
  expect(rows[1].repo, "↳ agent 0", "subagent label under the repo");
  expect(rows[1].model, "haiku-5-5", "subagent model");
  expect(rows[1].context, "93.6k", "subagent context");
  expect(rows[1].cost, "", "subagent has no cost of its own");

  // No main request seen yet: no model, and no main context (main_seen on the web page).
  std::vector<Session> unseen = {session("ffff0000", "", 400000, 0)};
  rows = active_rows(unseen, 0, NOW, 20);
  expect(rows[0].model, "", "no model yet");
  expect(rows[0].context, "", "no main context before a main request");
  expect_n(rows[0].context_hot, 0, "nothing hot before a main request");

  // Unknown figures show as –; a last_seen that does not parse too.
  Session dirty = session("dddd", "claude-sonnet-5-5", NAN, 0);
  dirty.usd = NAN;
  dirty.hook_ms = NAN;
  dirty.last_seen = "yesterday";
  rows = active_rows({dirty}, 0, NOW, 20);
  expect(rows[0].cost, "–", "unknown cost");
  expect(rows[0].hooks, "–", "unknown hooks");
  expect(rows[0].context, "–", "unknown context");
  expect(rows[0].seen, "–", "unparsed last seen");

  // More rows than the page holds: the last line says how many sessions were left off.
  std::vector<Session> many;
  for (int i = 0; i < 6; i++) many.push_back(session("s" + std::to_string(i) + "xxxx", "claude-opus-5-5", 1000, 1));
  rows = active_rows(many, 0, NOW, 5);
  expect_n(rows.size(), 5, "held to the page's rows");
  expect_n(rows[4].more, 1, "closing line");
  // 4 rows shown: s0, its agent, s1, its agent; 4 of 6 sessions left off.
  expect(rows[4].repo, "+4 more sessions", "sessions left off");
  // Sessions the fetch did not keep count too.
  rows = active_rows(many, 3, NOW, 50);
  expect(rows.back().repo, "+3 more sessions", "sessions the answer had past SESSIONS_MAX");
  // Only a subagent cut: says so.
  rows = active_rows({session("only", "claude-opus-5-5", 1000, 3)}, 0, NOW, 3);
  expect(rows.back().repo, "+2 more subagents", "subagents left off");
  expect_n(active_rows(many, 0, NOW, 0).size(), 0, "no room, no rows");
  // A single row left off is singular.
  std::vector<Session> two = {session("aaaa", "claude-opus-5-5", 1, 0), session("bbbb", "claude-opus-5-5", 1, 0),
                              session("cccc", "claude-opus-5-5", 1, 0)};
  rows = active_rows(two, 1, NOW, 10);
  expect(rows.back().repo, "+1 more session", "one session left off");

  // The detail: the whole id and host, the age with the local time, the context flagged.
  auto detail = session_detail(one[0], NOW, -360);
  expect(detail[0].value, "a1b2c3d4-e5f6", "detail whole session id");
  expect(detail[1].value, "host10.example.net", "detail whole host");
  expect(detail[3].value, "opus-5-5", "detail model");
  expect(detail[4].value, "36s ago · 11:44", "detail last seen in Chicago time");
  expect(detail[5].value, "851.0k", "detail context");
  expect_n(detail[5].hot, 1, "detail context hot");
  expect(detail[6].value, "6.1s", "detail hooks");
  expect(detail[7].value, "$12.50", "detail cost");
  auto unseen_detail = session_detail(unseen[0], NOW, 0);
  expect(unseen_detail[3].value, "no main request yet", "detail before a main request");
  expect(unseen_detail[5].value, "–", "detail context before a main request");

  auto agents = detail_agents(one[0], NOW);
  expect_n(agents.size(), 2, "detail lists every subagent");
  expect(agents[0].label, "agent 0", "detail agent label");
  expect(agents[0].seen, "5m", "detail agent age");
  expect_n(agents[0].model_colour, 3, "detail agent haiku colour");

  // The detail's subagent columns: model and a hot context in colour, plain text otherwise.
  const uint32_t colours[6] = {0x7d8a98, 0xe8a54b, 0x6fc3ea, 0x9be08b, 0xc670c0, 0x7d8a98};
  std::string list[4];
  agent_list(one[0], NOW, colours, 0xe0675a, 6, list);
  expect(list[0], "agent 0\nagent 1", "agent labels");
  expect(list[1], "#9BE08B haiku-5-5#\n#9BE08B haiku-5-5#", "agent models in their colour");
  expect(list[2], "93.6k\n93.6k", "agent contexts");
  expect(list[3], "5m\n5m", "agent ages");
  Session crowd = session("crowd", "claude-opus-5-5", 1, 9);
  crowd.subagents[0].tokens = 900000;
  crowd.subagents[1].model = "claude-#FF0000";
  agent_list(crowd, NOW, colours, 0xe0675a, 6, list);
  expect(list[0], "agent 0\nagent 1\nagent 2\nagent 3\nagent 4\n+4 more", "agent list held to its lines");
  expect_n(std::count(list[1].begin(), list[1].end(), '\n'), 4, "five model lines");
  expect(list[2].substr(0, list[2].find('\n')), "#E0675A 900.0k#", "hot agent context in warn");
  expect(list[1].substr(list[1].find('\n') + 1, list[1].find('\n', list[1].find('\n') + 1) - list[1].find('\n') - 1),
         "#7D8A98  FF0000#", "a model's '#' never recolors");
  crowd.subagents.resize(2);
  crowd.subagents_dropped = 3;
  agent_list(crowd, NOW, colours, 0xe0675a, 6, list);
  expect(list[0], "agent 0\nagent 1\n+3 more", "agents the fetch left off count");
  agent_list(unseen[0], NOW, colours, 0xe0675a, 6, list);
  expect(list[0], "none", "no subagents");
  expect(list[1], "", "no subagent models");

  // The live marker, as the web page's.
  expect(live_marker("2026-12-04T17:45:21Z", false, -360), "live 11:45", "live marker");
  expect(live_marker("2026-12-04T17:45:21Z", true, -360), "stale 11:45", "stale marker");
  expect(live_marker("", true, 0), "stale", "stale with no read yet");

  // A fresh answer: the open detail follows its session by id, and closes when it has gone.
  expect_n(find_session(many, "s3xxxx"), 3, "found again by id");
  expect_n(find_session(many, "gone"), -1, "gone");

  // A row's bar: its context against the 1M window, warn once hot, none without a context.
  Bar hot = context_bar(active_rows(one, 0, NOW, 20)[0]);
  expect_n(hot.n, 1, "context bar");
  expect_n(std::lround(hot.seg[0].to * 1000), 851, "851k of the window");
  expect_n(hot.seg[0].colour, BAR_WARN, "hot context in warn");
  ActiveRow cool;
  cool.context_tokens = 128900;
  Bar cb = context_bar(cool);
  expect_n(std::lround(cb.seg[0].to * 1000), 129, "128.9k of the window");
  expect_n(cb.seg[0].colour, BAR_MODEL, "a cool context in its model's colour");
  ActiveRow blank;
  expect_n(context_bar(blank).n, 0, "no context, no bar");
  ActiveRow more;
  more.more = true;
  more.context_tokens = 5000;
  expect_n(context_bar(more).n, 0, "the closing line has no bar");
  std::vector<Session> quiet = {session("q1", "", 900000, 0)};
  expect_n(context_bar(active_rows(quiet, 0, NOW, 20)[0]).n, 0, "no main request seen, no bar");
  ActiveRow huge;
  huge.context_tokens = 1.4e6;
  expect_n(std::lround(context_bar(huge).seg[0].to * 1000), 1000, "held to the window");

  // The context chart over the table, as web Today's (context_chart_view_service).
  expect_n((long long)nice_ceiling(100000), 100000, "nice ceiling of a round value");
  expect_n((long long)nice_ceiling(120000), 200000, "nice ceiling: 2x");
  expect_n((long long)nice_ceiling(210000), 250000, "nice ceiling: 2.5x");
  expect_n((long long)nice_ceiling(862000), 1000000, "nice ceiling: the next power of ten");
  expect_n((long long)nice_ceiling(0), 0, "nice ceiling of 0");
  expect_n(context_plot({}).lines.size(), 0, "no session, no line");
  Session ctx = session("c1", "claude-opus-5-5", 412000, 1);  // its subagent "agent 0" is haiku
  AgentStrip main_strip;
  main_strip.label = "main";
  main_strip.main = true;
  main_strip.points = {{10, 40}, {12, 80}, {20, 300}, {59, 412}};
  AgentStrip sub_strip;
  sub_strip.label = "agent 0";
  sub_strip.points = {{58, 90}};
  AgentStrip unknown_sub;
  unknown_sub.label = "gone";
  unknown_sub.points = {{30, 5}, {30, 9}, {-1, 7}, {60, 7}};
  AgentStrip empty_strip;
  empty_strip.label = "quiet";
  ctx.context = {main_strip, sub_strip, unknown_sub, empty_strip};
  ContextPlot plot = context_plot({ctx});
  expect_n(plot.lines.size(), 3, "a line per agent with a point; none for an agent with none");
  expect_n(plot.lines[2].main, 1, "the main agent's line drawn last, over its subagents'");
  expect_n(plot.lines[2].colour, 1, "the main agent in its session's model's colour (opus)");
  expect_n(plot.lines[0].colour, 3, "a subagent in its own model's colour (haiku)");
  expect_n(plot.lines[1].colour, 5, "a subagent the answer does not list in grey");
  expect_n(std::lround(plot.lines[2].tokens[10]), 40000, "a point in tokens");
  expect_n(std::lround(plot.lines[2].tokens[11]), 60000, "a minute between two points 2 minutes apart on the line");
  expect_n(std::isnan(plot.lines[2].tokens[15]), 1, "a gap of 8 minutes breaks the line");
  expect_n(std::isnan(plot.lines[2].tokens[9]), 1, "nothing before the first point");
  expect_n(std::lround(plot.lines[2].tokens[59]), 412000, "the last minute");
  expect_n(std::lround(plot.lines[1].tokens[30]), 5000, "a minute sent twice keeps the first");
  expect_n(plot.lines[1].tokens.size(), (long long)CONTEXT_MINUTES, "a value a minute");
  expect_n((long long)plot.top, 500000, "the scale's top: a round value over the peak");
  expect_n(plot.warn, 0, "no warning level under 850k");
  AgentStrip told = unknown_sub;
  told.model = "claude-sonnet-5-5";
  ctx.context = {told};
  expect_n(context_plot({ctx}).lines[0].colour, 2, "a strip's own model before the subagent list (sonnet)");
  main_strip.points = {{59, 862}};
  ctx.context = {main_strip};
  ContextPlot hot_plot = context_plot({ctx});
  expect_n((long long)hot_plot.top, 1000000, "a peak past 850k");
  expect_n(hot_plot.warn, 1, "the warning level once the scale reaches it");
  main_strip.points = {{59, 3}};
  ctx.context = {main_strip};
  expect_n((long long)context_plot({ctx}).top, 100000, "the scale never below 100k");

  if (failures) {
    std::printf("test_sessions_view: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("sessions_view: all passed\n");
  return 0;
}
