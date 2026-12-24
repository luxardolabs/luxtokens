// trends_view.h shows GET /usage/trends as the web page's Trends does: its figures, labels, chart
// scale and heatmap shades, checked against the web page's own functions (chart_view_service,
// template_filters.change_pct, trends_view_service.trend) on the same inputs. Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/trends_view.h"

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

static void expect_d(double got, double want, const char *what) {
  if (std::fabs(got - want) > 1e-9) {
    std::printf("FAIL %s: got %.12g, want %.12g\n", what, got, want);
    failures++;
  }
}

static std::string joined(const std::vector<size_t> &v) {
  std::string s;
  for (size_t x : v) s += (s.empty() ? "" : ",") + std::to_string(x);
  return s;
}

int main() {
  // WHEN's insights: the peak hour, the busiest day and time, and the working hours' share.
  {
    double week[7][24] = {};
    week[1][11] = 40;  // Tue 11a, the peak
    week[1][14] = 20;
    week[2][11] = 30;
    week[5][22] = 10;  // Saturday night: outside working hours
    auto in = when_insights(week);
    expect_n((long long)in.size(), 4, "four insights");
    expect(in[0].label, "PEAK HOUR", "peak label");
    expect(in[0].value, "Tue " + hour_label(11), "the peak hour");
    expect(in[0].note, usd(40) + " in that hour", "the peak's spend");
    expect(in[1].value, "Tue", "the busiest day");
    expect(in[1].note, "60% of the spend", "its share");
    expect(in[2].value, hour_label(11), "the busiest time of day");
    expect(in[2].note, "70% of the spend", "its share");
    expect(in[3].value, "90%", "the working hours' share");
    double none[7][24] = {};
    auto empty = when_insights(none);
    expect(empty[0].value, UNKNOWN, "no spend: no peak");
    expect(empty[0].note, "no spend in the range", "no spend: said so");
  }

  std::vector<double> vals = {0, 3, 1, 4, 1, 5, 9, 2, 6, 5, 3, 5, 0};
  std::vector<double> lv = heat_levels(vals);
  auto pos = heat_positions(vals);

  // The calendar for 2026-11-05 .. 2026-12-04.
  std::vector<TrendDay> days;
  long long d0 = 0;
  day_number("2026-11-05", &d0);
  for (int i = 0; i < 30; i++) {
    long long d = d0 + i;
    // YYYY-MM-DD of day d, through the epoch arithmetic the firmware uses.
    long long z = d + 719468, era = (z >= 0 ? z : z - 146096) / 146097, doe = z - era * 146097;
    long long yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365, y = yoe + era * 400;
    long long doy = doe - (365 * yoe + yoe / 4 - yoe / 100), mp = (5 * doy + 2) / 153;
    long long dd = doy - (153 * mp + 2) / 5 + 1, mm = mp < 10 ? mp + 3 : mp - 9;
    y += mm <= 2;
    char buf[64];
    snprintf(buf, sizeof(buf), "%04lld-%02lld-%02lld", y, mm, dd);
    days.push_back({buf, (double)i, true});
  }
  expect(days.back().date, "2026-12-04", "the test's own days end on Dec 4");
  int cal_weeks = 0;
  auto cells = calendar_cells(days, &cal_weeks);
  long long cal_padding = 0;
  int cal_first_week = -1, cal_first_wd = -1, cal_last_week = -1, cal_last_wd = -1;
  for (const CalendarCell &c : cells) {
    if (c.day < 0) cal_padding++;
    if (c.day == 0) { cal_first_week = c.week; cal_first_wd = c.weekday; }
    if (c.day == 29) { cal_last_week = c.week; cal_last_wd = c.weekday; }
  }

  // DAYS' two bands: 53 weeks are 27 above and 26 below; a band's columns run side to side, the
  // last ending its gap at the width, for any number of weeks a calendar holds.
  expect_n(calendar_half(53), 27, "53 weeks: 27 in the top band");
  expect_n(calendar_half(54), 27, "54 weeks: 27 in each");
  expect_n(calendar_half(0), 0, "no weeks, no band");
  int cx = 0, cw = 0;
  calendar_column(0, 27, 1133, 5, &cx, &cw);
  expect_n(cx, 0, "first column at the left");
  expect_n(cw, 36, "a column 1133/27 wide, less the gap");
  int most_half = calendar_half((int)(CALENDAR_DAYS_MAX / 7) + 1);
  for (int half : {27, most_half}) {
    int end = 0;
    for (int col = 0; col < half; col++) {
      calendar_column(col, half, 1133, 5, &cx, &cw);
      if (cx != end || cw < 1) failures++;
      end = cx + cw + 5;
    }
    expect_n(end, 1133, "the columns end at the width");
  }
  calendar_column(3, 0, 1133, 5, &cx, &cw);
  expect_n(cw, 0, "no weeks, no column");

  // Generated from the web page's Python (gen_trends.py): the same inputs, its outputs.
  expect_d(nice_ceiling(0), 0.0, "nice_ceiling 0");
  expect_d(nice_ceiling(0.4), 0.5, "nice_ceiling 0.4");
  expect_d(nice_ceiling(1), 1.0, "nice_ceiling 1");
  expect_d(nice_ceiling(7.3), 10.0, "nice_ceiling 7.3");
  expect_d(nice_ceiling(19), 20.0, "nice_ceiling 19");
  expect_d(nice_ceiling(20), 20.0, "nice_ceiling 20");
  expect_d(nice_ceiling(21), 25.0, "nice_ceiling 21");
  expect_d(nice_ceiling(240), 250.0, "nice_ceiling 240");
  expect_d(nice_ceiling(2400.01), 2500.0, "nice_ceiling 2400.01");
  expect_d(nice_ceiling(99999), 100000.0, "nice_ceiling 99999");
  // levels([0, 3, 1, 4, 1, 5, 9, 2, 6, 5, 3, 5, 0]) = [1, 2, 4, 5]
  expect_d(lv[0], 1, "level start 0");
  expect_d(lv[1], 2, "level start 1");
  expect_d(lv[2], 4, "level start 2");
  expect_d(lv[3], 5, "level start 3");
  expect_d(pos[1], 0.05, "position of 1");
  expect_d(pos[2], 0.2, "position of 2");
  expect_d(pos[3], 0.35, "position of 3");
  expect_d(pos[4], 0.5, "position of 4");
  expect_d(pos[5], 0.7, "position of 5");
  expect_d(pos[6], 0.9, "position of 6");
  expect_d(pos[9], 1.0, "position of 9");
  expect_n(heat_level(0, lv), 0, "level of 0");
  expect_n(heat_level(1, lv), 1, "level of 1");
  expect_n(heat_level(2, lv), 2, "level of 2");
  expect_n(heat_level(3, lv), 2, "level of 3");
  expect_n(heat_level(5, lv), 4, "level of 5");
  expect_n(heat_level(9, lv), 4, "level of 9");
  // _spread(30, 5) = ['0', '7', '14', '22', '29']
  expect(joined(spread(30, 5)), "0,7,14,22,29", "spread 30 over 5");
  expect(change_pct(NAN), "–", "change_pct None");
  expect(change_pct(0.3), "±0%", "change_pct 0.3");
  expect(change_pct(-0.4), "±0%", "change_pct -0.4");
  expect(change_pct(12.4), "▲ 12%", "change_pct 12.4");
  expect(change_pct(9999.4), "▲ 9,999%", "change_pct under 10,000");
  expect(change_pct(99999999.0), "▲ 100M%", "change_pct compact");
  expect(change_pct(-12000), "▼ 12.0k%", "change_pct compact fall");
  expect(change_pct(12.5), "▲ 12%", "change_pct 12.5");
  expect(change_pct(-8), "▼ 8%", "change_pct -8");
  expect(change_pct(1234.6), "▲ 1,235%", "change_pct 1234.6");
  expect(trend(12, "spend"), "bad", "trend 12 spend");
  expect(trend(12, "commits"), "good", "trend 12 commits");
  expect(trend(-8, "tokens"), "good", "trend -8 tokens");
  expect(trend(-8, "sessions"), "bad", "trend -8 sessions");
  expect(trend(0.2, "spend"), "flat", "trend 0.2 spend");
  expect(trend(NAN, "lines"), "flat", "trend None lines");
  expect_n(cal_weeks, 53, "calendar weeks");
  expect_n(cal_padding, 339, "calendar padding days");
  expect_n(cal_first_week, 48, "first day week"); expect_n(cal_first_wd, 3, "first day weekday");
  expect_n(cal_last_week, 52, "last day week"); expect_n(cal_last_wd, 4, "last day weekday");

  // The calendar's month labels, as the web page's _calendar names them (padding weeks included).
  std::string months;
  for (const MonthLabel &m : calendar_months(days)) months += std::to_string(m.week) + ":" + m.text + " ";
  expect(months, "0:Dec 4:Jan 8:Feb 12:Mar 17:Apr 21:May 26:Jun 30:Jul 34:Aug 39:Sep 43:Oct 47:Nov 52:Dec ",
         "calendar month labels");

  // Figures in their unit, and the range's label as the web page's header (_span).
  expect(amount(1234.5, "usd"), "$1,234.50", "amount in dollars");
  expect(amount(55534265, "count"), "55.5M", "amount as a count");
  expect(span_label("2026-11-05", "2026-12-04", 30), "Nov 5 – Dec 4 · 30 days", "span label");
  expect(span_label("2026-12-04", "2026-12-04", 1), "Dec 4 · 1 day", "one day");
  expect(span_label("2025-12-20", "2026-01-03", 15), "Dec 20, 2025 – Jan 3, 2026 · 15 days", "across a year");
  expect(span_label("nope", "2026-12-04", 3), "", "unparsed range");
  expect(bar_label("2026-11-05", "day"), "Nov 5", "a day bar");
  expect(bar_label("2026-12-01", "month"), "Dec", "a month bar");
  expect(bar_label("2026-01-01", "month"), "Jan 2026", "January names its year");

  // The chart's top: the tallest bar's known parts, or the line, rounded up nicely.
  std::vector<TrendBar> bars = {{"2026-12-01", 7, {3, 4}, false}, {"2026-12-02", NAN, {NAN, 12}, false}};
  expect_d(chart_top(bars, {}), 20.0, "top from the tallest bar's known parts");
  expect_d(chart_top(bars, {NAN, 21}), 25.0, "the line can raise it");
  expect_d(chart_top({}, {}), 0.0, "empty chart");

  // Heat colours: the bottom of the scale is --h1, the top --h4.
  const uint32_t h[4] = {0x102030, 0x405060, 0x8090a0, 0xc0d0e0};
  auto places = heat_positions({1, 9});
  expect_n(heat_colour(1, places, h), 0x102030, "the least is h1");
  expect_n(heat_colour(9, places, h), 0xc0d0e0, "the most is h4");

  // The page's buttons: a choice changes the next read and marks the page as reading.
  TrendsRead &r = trends_read();
  expect(trends_query(r), "range=30d&measure=usd&group=day&stack=parts", "the web page's defaults");
  expect(chart_title(r), "spend per day", "chart title");
  trends_pick("range", "90d");
  trends_pick("stack", "repo");
  expect(trends_query(r), "range=90d&measure=usd&group=day&stack=repo", "picked range and stack");
  expect_n(r.loading, 1, "reading");
  r.loading = false;
  trends_pick("range", "90d");
  expect_n(r.loading, 0, "the same choice reads nothing");
  trends_pick("measure", "tokens&x=1");
  expect(r.measure, "usd", "a value the server does not know is its first");
  trends_pick("group", "week");
  trends_pick("measure", "sessions");
  expect(chart_title(r), "sessions per week", "chart title follows the choices");
  trends_pick("colour", "red");
  expect(trends_query(r), "range=90d&measure=sessions&group=week&stack=repo", "an unknown field changes nothing");
  trends_pick("stack", "user");
  expect(r.stack, "user", "stacked by user (docs/API.md stack=user)");
  trends_pick("stack", "repo");

  // Filters, as the web page's: each tap adds a value to its dimension's filter or takes it out,
  // and the next read asks for every one, once per value, in the API's dimension order.
  expect(query_value("ok-1._~"), "ok-1._~", "unreserved characters stay");
  expect(query_value("a b&c=d/é+"), "a%20b%26c%3Dd%2F%C3%A9%2B", "everything else is escaped");
  r.loading = false;
  trends_toggle_filter("host", "mini.lan");
  trends_toggle_filter("repo", "luxtokens");
  trends_toggle_filter("repo", "lux wx");
  expect(trends_query(r), "range=90d&measure=sessions&group=week&stack=repo&repo=luxtokens&repo=lux%20wx&host=mini.lan",
         "filters follow the choices, repo before host");
  expect_n(r.loading, 1, "a filter reads again");
  trends_toggle_filter("repo", "luxtokens");
  expect(trends_query(r), "range=90d&measure=sessions&group=week&stack=repo&repo=lux%20wx&host=mini.lan",
         "a second tap takes the value out");
  trends_toggle_filter("colour", "red");
  trends_toggle_filter("model", "");
  trends_toggle_filter("model", std::string(201, 'm'));
  expect(trends_query(r), "range=90d&measure=sessions&group=week&stack=repo&repo=lux%20wx&host=mini.lan",
         "an unknown dimension, an empty value and one over 200 characters change nothing");
  for (int i = 0; i < 25; i++) trends_toggle_filter("skill", "s" + std::to_string(i));
  expect_n((long long)r.filters["skill"].size(), 20, "at most 20 values a dimension, as the API keeps");
  trends_clear_filter("skill");
  expect_n((long long)r.filters.count("skill"), 0, "clearing a dimension drops it");
  expect_n((long long)filter_chips(r).size(), 2, "one chip per value chosen");
  expect(filter_chips(r)[0].dimension + "=" + filter_chips(r)[0].value, "repo=lux wx", "chips in dimension order");
  expect(filter_chips(r)[1].dimension + "=" + filter_chips(r)[1].value, "host=mini.lan", "then host");

  // The values on offer: the answer's, in its order (most spent first), the chosen ones always
  // among them, at most 12 shown; a dimension with one value or none, and nothing chosen, filters
  // nothing and is left out.
  r.options["host"] = {"studio.lan", "air.lan"};
  r.options["model"] = {"opus"};
  r.options["skill"] = {};
  for (int i = 0; i < 15; i++) r.options["mcp"].push_back("m" + std::to_string(i));
  std::vector<FilterGroup> menu = filter_menu(r);
  expect_n((long long)menu.size(), 2, "host and mcp: model has one value, skill none, repo has its own row");
  expect(menu[0].dimension, "host", "the API's order");
  expect_n((long long)menu[0].values.size(), 3, "the offered two and the chosen one");
  expect(menu[0].values[2].label, "mini.lan", "the chosen value the answer did not offer, last");
  expect_n(menu[0].values[2].selected, 1, "and selected");
  expect_n(menu[0].values[0].selected, 0, "an offered value not chosen");
  expect_n((long long)menu[1].values.size(), 12, "at most 12 shown");
  r.options["repo"] = {"luxtokens", "luxwx"};
  FilterGroup repos = repo_row(r);
  expect(repos.values[0].label, "all", "the repo row starts with all");
  expect_n(repos.values[0].selected, 0, "all is not chosen while a repo is");
  expect_n((long long)repos.values.size(), 4, "all, the two offered, and the chosen one");
  trends_clear_filters();
  expect_n((long long)r.filters.size(), 0, "clear all");
  expect_n(repo_row(r).values[0].selected, 1, "all is chosen with no repo filter");
  expect(trends_query(r), "range=90d&measure=sessions&group=week&stack=repo", "no filters, no parameters");
  trends_toggle_filter("user", "me@example.com");
  trends_toggle_filter("source", "cli");
  expect(trends_query(r), "range=90d&measure=sessions&group=week&stack=repo&source=cli&user=me%40example.com",
         "the user filter (docs/API.md user=), last as the API lists it");
  r.options["user"] = {"me@example.com", "(none)"};
  std::vector<FilterGroup> with_user = filter_menu(r);
  expect(with_user.back().dimension, "user", "the menu's last row is user");
  trends_clear_filters();
  r.options.clear();
  r.options.clear();

  // A button can only ask for what the server knows.
  expect(one_of("90d", TREND_RANGES, 6), "90d", "a known range");
  expect(one_of("custom", TREND_RANGES, 6), "7d", "anything else is the first");

  // Pulse figures: short label, compact money, the change and whether it is good.
  TrendPulse week;
  week.label = "this week";
  week.cards[0] = {2310.55, 2063.0, 12.0, true};
  week.cards[2] = {96, 104, -7.7, true};
  week.cards[3] = {18200, NAN, NAN, false};
  PulseFigure spend = pulse_figure(week, 0);
  expect(spend.label, "week", "pulse label drops this");
  expect(spend.value, "$2.3k", "pulse money compact");
  expect(spend.change, "▲ 12%", "pulse change");
  expect(spend.how, "bad", "more spend is bad");
  PulseFigure sessions = pulse_figure(week, 2);
  expect(sessions.value, "96", "pulse count");
  expect(sessions.change, "▼ 8%", "pulse fall");
  expect(sessions.how, "bad", "fewer sessions is bad");
  PulseFigure lines = pulse_figure(week, 3);
  expect(lines.value, "18.2k", "pulse lines");
  expect(lines.change, "–", "nothing to compare");
  expect(lines.how, "flat", "nothing to compare is flat");
  expect(pulse_figure(week, 1).value, "–", "an unread card is unknown");
  expect(pulse_figure(week, 0).value, "$2.3k", "repeatable");
  // The cache's two: the hit rate as a percent to one place, what caching saved as compact money;
  // more of either is good.
  week.cards[5] = {94.06, 92.8, 1.4, true};
  week.cards[6] = {6420.10, 5530.0, 16.1, true};
  PulseFigure hit = pulse_figure(week, 5);
  expect(hit.value, "94.1%", "pulse hit rate");
  expect(hit.how, "good", "a higher hit rate is good");
  PulseFigure saved = pulse_figure(week, 6);
  expect(saved.value, "$6.4k", "pulse saved, compact money");
  expect(saved.how, "good", "saving more is good");
  expect(pulse_figure(week, 7).value, "", "no eighth card");
  expect(amount(93.44, "percent"), "93.4%", "a card's percent to one place, as the web page's pct");
  expect(amount(NAN, "percent"), "–", "an unknown percent");
  expect(trend_card_unit(0), "usd", "spend in dollars");
  expect(trend_card_unit(5), "percent", "the hit rate in percent");
  expect(trend_card_unit(6), "usd", "what caching saved in dollars");
  expect(trend_card_unit(2), "count", "sessions counted");
  // The row's first figure names its period, in the widest form its column holds.
  const PulseFigure spent = pulse_figure(week, 0);
  std::string forms;
  for (int form = 0; form < PULSE_FORMS; form++) {
    const PulseHead head = pulse_head(spent, form);
    forms += head.label + " " + spent.value + " " + head.change + "|";
  }
  expect(forms, "week $2.3k ▲ 12%|week $2.3k ▲12%|wk $2.3k ▲ 12%|wk $2.3k ▲12%|", "a pulse row's forms, widest first");
  PulseFigure month;
  month.label = "month";
  month.change = UNKNOWN;
  expect(pulse_head(month, 3).label + pulse_head(month, 3).change, "mo–", "the month short, nothing to close up");
  TrendPulse odd;
  odd.label = "last 3 days";
  expect(pulse_figure(odd, 0).label, "last 3 days", "a label without this stays");
  expect(pulse_figure(odd, 9).value, "", "a metric out of range is empty");
  expect(pulse_figure(odd, 0).value, "–", "no spend read");

  // The run rate line.
  expect(run_rate_line(16010.41), "month on pace for $16,010.41", "run rate");
  expect(run_rate_line(NAN), "", "no run rate in the month's first hour");

  // One paint draws TRENDS (19), WHEN (20) and DAYS (24): with one of them on screen it draws that
  // page alone (each is painted again when it comes up); on any other screen (a palette from GET
  // /config) it draws all three.
  expect_n(trends_paints(19, 19), 1, "TRENDS on screen draws TRENDS");
  expect_n(trends_paints(19, 20), 0, "TRENDS on screen leaves WHEN");
  expect_n(trends_paints(19, 24), 0, "TRENDS on screen leaves DAYS");
  expect_n(trends_paints(20, 20), 1, "WHEN on screen draws WHEN");
  expect_n(trends_paints(20, 19), 0, "WHEN on screen leaves TRENDS");
  expect_n(trends_paints(24, 24), 1, "DAYS on screen draws DAYS");
  expect_n(trends_paints(24, 20), 0, "DAYS on screen leaves WHEN");
  expect_n(trends_paints(12, 19), 1, "another page: TRENDS drawn");
  expect_n(trends_paints(12, 20), 1, "another page: WHEN drawn");
  expect_n(trends_paints(12, 24), 1, "another page: DAYS drawn");

  if (failures) {
    std::printf("test_trends_view: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("trends_view: all passed\n");
  return 0;
}
