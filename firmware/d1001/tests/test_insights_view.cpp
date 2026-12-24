// insights_view.h builds INSIGHTS' sections and alert lines from GET /usage/insights, as a glance
// at the web's Insights page. Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/insights_view.h"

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

static InsightRow row(const std::string &name, double runs, double total_ms = NAN, double failed = NAN,
                      double p50 = NAN, bool hot = false) {
  InsightRow r;
  r.name = name;
  r.runs = runs;
  r.total_ms = total_ms;
  r.failed = failed;
  r.p50_ms = p50;
  r.hot = hot;
  return r;
}

int main() {
  // Hooks: by their time, the runs beside; a bar against the section's longest.
  std::vector<InsightRow> hooks = {row("PreToolUse:Bash", 12526, 43800000, NAN, NAN, true), row("Stop", 340, 21900000),
                                   row("SessionStart", 12, NAN)};
  auto h = insight_lines(hooks, InsightSection::Hooks, 8);
  expect_n(h.size(), 3, "a line per hook");
  expect(h[0].name, "PreToolUse:Bash", "hook name");
  expect(h[0].figure, duration(43800000), "a hook's figure is its time");
  expect(h[0].second, "12,526", "its runs beside");
  expect_n(std::lround(h[0].frac * 100), 100, "the longest fills its bar");
  expect_n(std::lround(h[1].frac * 100), 50, "half the time, half the bar");
  expect_n(h[0].hot, 1, "a hook past its threshold is hot");
  expect_n(std::isnan(h[2].frac), 1, "an unknown time has no bar");
  expect_n(insight_bar(h[0]).n, 1, "a bar");
  expect_n(insight_bar(h[0]).seg[0].colour, BAR_WARN, "a hot row's bar in warn");
  expect_n(insight_bar(h[1]).seg[0].colour, BAR_ACCENT, "a row's bar in the accent");
  expect_n(std::lround(insight_bar(h[1]).seg[0].to * 100), 50, "a bar's length");
  expect_n(insight_bar(h[2]).n, 0, "no bar with nothing to measure");
  expect(h[2].figure, UNKNOWN, "an unknown time shows as unknown");

  // Tools: by runs, the failures beside, in warn when the tool is past its threshold.
  auto t = insight_lines({row("Bash", 4000, NAN, 12, NAN, true), row("Read", 1000, NAN, 0)}, InsightSection::Tools, 8);
  expect(t[0].figure, "4,000", "a tool's figure is its runs");
  expect(t[0].second, "12", "its failures beside");
  expect_n(t[0].second_hot, 1, "failures in warn past the threshold");
  expect_n(t[1].second_hot, 0, "failures plain otherwise");
  expect_n(std::lround(t[1].frac * 100), 25, "a tool's bar by runs");

  // Subagent types: runs, a typical run beside. Skills: times used, nothing beside.
  auto a = insight_lines({row("Explore", 30, NAN, NAN, 41000)}, InsightSection::Agents, 8);
  expect(a[0].figure, "30", "a subagent type's runs");
  expect(a[0].second, duration(41000), "its typical run beside");
  auto s = insight_lines({row("wrap-up", 7)}, InsightSection::Skills, 8);
  expect(s[0].figure, "7", "a skill's times used");
  expect(s[0].second, "", "nothing beside a skill");

  // More rows than the section holds: the last line says how many.
  std::vector<InsightRow> many;
  for (int i = 0; i < 8; i++) many.push_back(row("tool " + std::to_string(i), 100 - i));
  auto cut = insight_lines(many, InsightSection::Tools, 5);
  expect_n(cut.size(), 5, "held to the lines it has room for");
  expect(cut[4].name, "+4 more", "the rest counted");
  expect_n(cut[4].more, 1, "the closing line");
  expect_n(insight_lines(many, InsightSection::Tools, 0).size(), 0, "no room, no line");
  expect_n(insight_lines({}, InsightSection::Hooks, 8).size(), 0, "an empty list, no line");

  // The alert lines: as sent, the last saying how many more when they do not all fit.
  std::vector<std::string> alerts = {"a", "b", "c", "d"};
  auto al = insight_alerts(alerts, 2);
  expect_n(al.size(), 2, "alerts held to their room");
  expect(al[1], "+3 more need a look", "the rest counted");
  expect(insight_alerts({"a", "b"}, 1)[0], "+2 more need a look", "one line of room: the count alone");
  expect(insight_alerts({"a", "b", "c"}, 2)[1], "+2 more need a look", "two left");
  expect(insight_alerts({"a", "b"}, 1)[0], "+2 more need a look", "count wording");
  expect(insight_alerts({"x", "y"}, 2)[1], "y", "all shown when they fit");

  // The aside: the span and the day's compactions.
  InsightsRead r;
  expect(insight_top_aside(r), "last day", "no compactions read");
  r.compactions = 1;
  expect(insight_top_aside(r), "last day · 1 compaction", "one compaction");
  r.compactions = 12;
  expect(insight_top_aside(r), "last day · 12 compactions", "compactions");

  if (failures) {
    std::printf("test_insights_view: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("insights_view: all passed\n");
  return 0;
}
