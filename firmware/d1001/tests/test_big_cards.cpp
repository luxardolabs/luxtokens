// big_cards.h: the SPARK, NOW and MONTH cards' figures, from the answers the other pages read.
// Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/big_cards.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

static void expect_d(double got, double want, const char *what) {
  bool same = std::isnan(want) ? std::isnan(got) : std::fabs(got - want) < 1e-9;
  if (!same) {
    std::printf("FAIL %s: got %.12g, want %.12g\n", what, got, want);
    failures++;
  }
}

static void expect_b(bool got, bool want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %d, want %d\n", what, got, want);
    failures++;
  }
}

static std::string joined(const std::vector<int> &v) {
  std::string s;
  for (int x : v) s += (s.empty() ? "" : ",") + std::to_string(x);
  return s;
}

int main() {
  // ── SPARK: the 6 h's total is every known bucket; nothing known is unknown, not $0.00.
  {
    std::vector<SparkBand> bands = {{"opus", {1.25, NAN, 2.5}, 1}, {"sonnet", {0.25, 0, -0.5}, 2}};
    expect_d(spark_total(bands), 3.5, "spark total skips an unknown bucket, counts a refund");
    expect_d(spark_total({{"opus", {NAN, NAN}, 1}}), NAN, "spark total with nothing known");
    expect_d(spark_total({}), NAN, "spark total with no band");
    expect_d(spark_total({{"opus", {1e300}, 1}}), NAN, "spark total refuses a figure past MAX_USD");
  }

  // ── NOW: before the first read nothing is known.
  {
    SessionsRead r;
    NowFigures f = now_figures(r);
    expect_d(f.sessions, NAN, "sessions unknown before a read");
    expect_d(f.context, NAN, "context unknown before a read");
    expect_b(f.hot, false, "not hot before a read");
  }
  // A read with no session: 0 active, context unknown.
  {
    SessionsRead r;
    r.read_at = "2026-12-04T17:45:21Z";
    NowFigures f = now_figures(r);
    expect_d(f.sessions, 0, "no session is 0 active");
    expect_d(f.context, NAN, "no session has no context");
  }
  // The fullest context wins, a subagent's included; the dropped sessions count as active.
  {
    SessionsRead r;
    r.read_at = "2026-12-04T17:45:21Z";
    r.dropped = 2;
    Session a;
    a.repo = "luxtokens"; a.host = "host10.example.net"; a.model = "claude-opus-5-5"; a.context_tokens = 412000;
    Session b;
    b.repo = ""; b.host = "host20.example.net"; b.model = "claude-opus-5-5"; b.context_tokens = 120000;
    Subagent sub;
    sub.label = "Explore"; sub.tokens = 860000;
    b.subagents.push_back(sub);
    Session c;  // no main request seen: its own context does not count
    c.repo = "luxwx"; c.host = "host9"; c.model = ""; c.context_tokens = 990000;
    r.sessions = {a, b, c};
    NowFigures f = now_figures(r);
    expect_d(f.sessions, 5, "three listed and two dropped are five active");
    expect_d(f.context, 860000, "the subagent's context is the fullest");
    expect(f.where, "(none) · host20 · Explore", "the fullest context's place");
    expect_b(f.hot, true, "860k is hot, as the web page's context_hot");
    r.sessions[1].subagents.clear();
    f = now_figures(r);
    expect_d(f.context, 412000, "without it the main session's");
    expect(f.where, "luxtokens · host10", "the main session's place");
    expect_b(f.hot, false, "412k is not hot");
  }
  // 849,950 tokens shows as 850.0k, so it is hot (context_hot's rounding).
  {
    SessionsRead r;
    r.read_at = "x";
    Session a;
    a.repo = "r"; a.host = "h"; a.model = "m"; a.context_tokens = 849950;
    r.sessions = {a};
    expect_b(now_figures(r).hot, true, "849,950 rounds to 850.0k: hot");
    r.sessions[0].context_tokens = 849949;
    expect_b(now_figures(r).hot, false, "849,949 shows 849.9k: not hot");
  }

  // ── MONTH: the month so far is the trends answer's, else the overview's.
  {
    MonthRead r;
    expect_d(month_so_far(r, 812.5), 812.5, "month falls back to the overview's");
    r.month = 640.25;
    expect_d(month_so_far(r, 812.5), 640.25, "month from the pulse");
    expect_d(month_so_far(MonthRead(), NAN), NAN, "month unknown when neither knows it");
  }
  expect(month_against("2026-11-01", "2026-11-04"), "vs Nov 1 – Nov 4", "against several days");
  expect(month_against("2026-11-01", "2026-11-01"), "vs Nov 1", "against one day");
  expect(month_against("", "2026-11-04"), "", "against with no start");
  expect(month_against("2026-13-01", "2026-11-04"), "", "against with a bad date");
  expect(month_span("2026-12-01", "2026-12-04"), "Dec 1 – Dec 4 · 4 days", "the month so far");
  expect(month_span("2026-12-01", "2026-12-01"), "Dec 1 · 1 day", "the first of the month");
  expect(month_span("2026-12-04", "2026-12-01"), "", "an end before the start");
  expect(month_span("", "2026-12-01"), "", "no start");

  // The bars: the nice ceiling of the tallest; heights to scale, a small day at least 2 px,
  // an unknown or negative day 0.
  {
    std::vector<MonthBar> bars = {{"2026-11-05", 410, false}, {"2026-11-06", NAN, false},
                                  {"2026-11-07", 0.01, false}, {"2026-11-08", -3, false},
                                  {"2026-12-04", 180, true}};
    double top = month_top(bars);
    expect_d(top, 500, "top is the nice ceiling of 410");
    expect(joined(month_heights(bars, top, 300)), "246,0,2,0,108", "bar heights");
    expect(joined(month_heights(bars, 0, 300)), "0,0,0,0,0", "no top draws nothing");
    expect_d(month_top({}), 0, "no bars, no top");
    expect_d(month_top({{"2026-11-05", NAN, false}}), 0, "an unknown bar alone, no top");
  }
  // The day's average and best leave out today and the unknown days.
  {
    std::vector<MonthBar> bars = {{"2026-11-05", 400, false}, {"2026-11-06", NAN, false},
                                  {"2026-11-07", 200, false}, {"2026-12-04", 900, true}};
    MonthDays d = month_days(bars);
    expect_d(d.average, 300, "average of the full known days");
    expect_d(d.best, 400, "best full day");
    expect(d.best_day, "2026-11-05", "best day's date");
    MonthDays none = month_days({{"2026-12-04", 900, true}});
    expect_d(none.average, NAN, "today alone has no average");
    expect(none.best_day, "", "today alone has no best day");
  }

  if (failures) {
    std::printf("%d failure(s)\n", failures);
    return 1;
  }
  std::printf("test_big_cards: ok\n");
  return 0;
}
