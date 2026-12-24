// What a page says when a figure is unknown, small, merged, or told across a change: a figure nobody
// read is never shown as zero or as another day's. Run with `make unit`, from firmware/d1001.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/breakdown_view.h"
#include "../common/d1001/requests_view.h"
#include "../common/d1001/sessions_view.h"
#include "../common/d1001/spark_chart.h"
#include "../common/d1001/trends_view.h"

using namespace luxtokens_ui;

static int failures = 0;
static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

int main() {
  // WHEN: hours the server could not read are not "no spend".
  double week[7][24] = {};
  expect(when_insights(week)[0].note, "no spend in the range", "every hour zero");
  expect(when_insights(week, false)[0].note, "the hours could not be read", "no hours in the answer");
  week[2][5] = NAN;
  expect(when_insights(week)[0].note, "the hours could not be read", "an hour unknown and none spent");
  week[1][9] = 4;
  expect(when_insights(week)[0].value, "Tue 9a", "an hour unknown beside one spent");

  // TRENDS' gridline labels, as the web page's.
  expect(tick_label(25, "usd") + " " + tick_label(12.5, "usd"), "$25 $12.50", "top $25");
  expect(tick_label(0.5, "usd") + " " + tick_label(0.25, "usd"), "$0.50 $0.25", "top 50 cents");
  expect(tick_label(2500, "usd") + " " + tick_label(1250, "usd"), "$2.5k $1.2k", "past $1,000: compact");
  expect(tick_label(2500, "count"), "2.5k", "a count: compact");

  // DAYS: a week that ends one month and starts the next is named once, for the later.
  std::vector<TrendDay> days = {{"2026-11-30", 1, true}, {"2026-12-01", 1, true}, {"2026-12-02", 1, true}};
  auto months = calendar_months(days);
  for (size_t i = 1; i < months.size(); i++) {
    expect(months[i].week > months[i - 1].week ? "apart" : "together", "apart", "one month label a week");
  }
  // 53 weeks back from Wednesday 2027-09-01 start on Monday 2026-08-31: August's end, September's 1st.
  months = calendar_months({{"2027-09-01", 1, true}});
  expect(std::to_string(months[0].week) + months[0].text + std::to_string(months[1].week) + months[1].text, "0Sep4Oct",
         "the first week holds two months: the later names it");

  // TODAY BY: the server's merged row closes the list, counting its values.
  std::vector<BreakdownRow> rows;
  for (int i = 0; i < 49; i++) rows.push_back({"r" + std::to_string(i), 1, 0});
  rows.push_back({"other", 101, 101});
  auto bars = bar_lines(rows, 16);
  expect(bars.back().label + " " + bars.back().usd, "+135 more $135.00", "150 repos, 15 shown");
  expect(bar_detail(rows, "repo", 0)[2].second + ", " + bar_detail(rows, "repo", 0)[3].second, "0.7% of today, 1 of 150",
         "a share and a rank are of every repo");
  rows = {{"a", 5, 0}, {"other", 7, 3}};
  bars = bar_lines(rows, 16);
  expect(std::to_string(bars.size()) + bars[1].label + (bars[1].more ? " closing" : ""), "2+3 more closing", "a short list's merged row");
  rows[1].usd = NAN;
  expect(bar_lines(rows, 16)[1].usd, UNKNOWN, "a merged row with a part unknown");

  // The spark: the answer's own "other" is never beside the merged one.
  std::vector<std::string> models = {"other"};
  std::vector<std::vector<double>> usd_in = {{100}};
  for (int i = 0; i < 6; i++) models.push_back("local-" + std::to_string(i)), usd_in.push_back({10.0 - i});
  auto bands = spark_bands(models, usd_in, 1);
  int others = 0;
  double all = 0;
  for (const auto &b : bands) others += b.family == "other", all += b.total();
  expect(std::to_string(bands.size()) + " " + std::to_string(others) + " " + usd(all), "5 1 $145.00", "one other band, nothing lost");

  // A name on one line.
  expect(plain_line("x\ny\tz\x7f"), "x y z ", "control characters are spaces");
  expect(plain_line("caf\xC3\xA9 ↳"), "caf\xC3\xA9 ↳", "UTF-8 is left alone");
  Session s;
  Subagent a;
  a.label = "one\ntwo";
  a.model = "claude-opus-5-5\nx";
  s.subagents = {a};
  const uint32_t colours[6] = {};
  std::string list[4];
  agent_list(s, 0, colours, 0, 6, list);
  expect(list[0] + list[1].substr(list[1].find(' ')), "one two opus-5-5 x#", "a subagent's name adds no line");
  expect(other_tokens({1, 2, 3, 4, 1200}), " · 1.2k other", "HEADER's other tokens");
  expect(other_tokens({1, 2, 3, 4, 0}) + other_tokens({1, 2, 3, 4, NAN}) + other_tokens({1, 2, 3, 4}), "", "none, unknown, not named");

  // Across a daylight-saving change (2026-11-01 07:00Z, Chicago from -5 h to -6 h).
  const long long change = utc_epoch(2026, 11, 1, 7, 0, 0);
  std::vector<Request> asked(1);
  asked[0].at = "2026-11-01T06:50:00Z";
  ZoneChange &z = zone_change();
  const std::string chicago = "America/Chicago";
  zone_read(z, chicago, -300, change - 120);
  expect(ticker_rows(asked, -300)[0].time, "1:50 AM", "before the change");
  zone_read(z, chicago, -360, change + 130);
  expect(ticker_rows(asked, -360)[0].time, "1:50 AM", "the same request after it");
  expect(local_hhmm("2026-11-01T07:10:00Z", -360), "1:10 AM", "one made after it");
  zone_read(z, chicago, -360, change + 4000);
  expect(ticker_rows(asked, -360)[0].time, "1:50 AM", "and at the next read");
  z = ZoneChange();
  zone_read(z, chicago, -300, change - 90000);
  zone_read(z, chicago, -360, change + 130);
  expect(local_hhmm("2026-11-01T06:50:00Z", -360), "12:50 AM", "a day between the reads: when it changed is not known");
  z = ZoneChange();
  zone_read(z, chicago, -360, change);
  zone_read(z, "America/New_York", -300, change + 60);
  expect(local_hhmm("2026-11-01T06:50:00Z", -300), "1:50 AM", "another zone: every time in it");
  z = ZoneChange();

  if (failures) {
    std::printf("test_unknown_figures: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("unknown_figures: all passed\n");
  return 0;
}
