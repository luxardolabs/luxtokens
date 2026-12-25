// host_view.h builds HOSTS' rows as the web page's "hosts" section does (host_panel, _stack,
// _latest, _latest_total, _cores, _gib, sorted_hosts by name). Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/host_view.h"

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

static HostBand band(long long start, long long bucket, std::vector<double> values) {
  HostBand b;
  b.start = start;
  b.bucket = bucket;
  b.values = values;
  return b;
}

int main() {
  const long long END = 1796406321LL;  // 2026-12-04T17:45:21Z
  const long long SPAN = 6 * 3600;
  const long long START = END - SPAN;

  // Latest figures: one band's last point; the CPU bands' sum at their latest time.
  HostBand user = band(START, 300, {10, 20, 30});
  HostBand system = band(START, 300, {5, 6, NAN});
  HostBand iowait = band(START, 300, {1, 2, 3.5});
  HostBand cpu[3] = {user, system, iowait};
  expect(latest_total(cpu, 3), "34%", "cpu busy at the latest time (30 + 3.5; system sent none then)");
  expect(latest_pct(system), "6%", "a band's latest point");
  expect(latest_pct(band(START, 300, {NAN, NAN})), "–", "a band with no point");
  HostBand none[3];
  expect(latest_total(none, 3), "–", "no cpu point at all");

  // A measure whose newest point is over 15 minutes old, or over a bucket where that is longer, has
  // no figure now, whatever the host's others say.
  expect(std::to_string(figure_since(END, 300)), std::to_string(END - 900), "15 minutes at a 5 minute bucket");
  expect(std::to_string(figure_since(END, 1200)), std::to_string(END - 1200), "a bucket at 24h's 20 minutes");
  HostBand stopped = band(START, 300, {40, 50, NAN, NAN, NAN, NAN});
  stopped.since = START + 300;
  expect(latest_pct(stopped), "50%", "just inside: still its figure");
  stopped.since = START + 301;
  expect(latest_pct(stopped), "–", "past it: none");
  HostBand busy_cpu[3] = {stopped, stopped, HostBand()};
  expect(latest_total(busy_cpu, 3), "–", "cpu stopped: none");
  HostBand part[3] = {stopped, band(START, 300, {1, 2, 3}), HostBand()};
  part[1].since = START + 301;
  expect(latest_total(part, 3), "3%", "one part goes on: the figure is its");

  // Sizes.
  const double G = 1024.0 * 1024.0 * 1024.0;
  expect(cores_label(32), "of 32 cores", "cores");
  expect(cores_label(NAN), "", "cores unknown");
  expect(cores_label(0), "", "no cores reported");
  expect(gib_label(41 * G, 125.7 * G), "41.0 / 126 GiB", "memory sizes as _gib");
  expect(gib_label(NAN, 125.7 * G), "", "memory used unknown");

  // Natural order, as the web page's _name_key (checked against Python's sorted on the same names).
  std::vector<Host> hosts;
  for (const char *n : {"host10", "host9", "host20", "host12", "host09", "host30", "host", "a10b2", "a10b10"}) {
    Host h;
    h.host = n;
    hosts.push_back(h);
  }
  sort_by_name(hosts);
  std::string order;
  for (const Host &h : hosts) order += h.host + " ";
  expect(order, "a10b2 a10b10 host host9 host09 host10 host12 host20 host30 ", "natural host order");

  // Stacking: each band on the ones below, a missing point adding nothing, held to the chart.
  HostBand a = band(START, SPAN / 2, {20, 60});
  HostBand b = band(START, SPAN / 2, {30, 70});
  HostBand ab[2] = {a, b};
  auto tops = host_tops(ab, 2, END, SPAN, 10, 102);
  expect_n(tops[0][0], 20, "first band's top, first half");
  expect_n(tops[1][0], 50, "second band stacked on it");
  expect_n(tops[1][9], 100, "the sum held to the chart (60 + 70)");
  // Between two points the chart runs straight, as the web page's polygon does: a quarter of the
  // way from 20 (at START) to 60 (at the middle) is 30 at an eighth of the span.
  expect_n((long long)std::lround(a.along(START + SPAN / 8)), 30, "straight between points");
  expect_n((long long)std::lround(a.along(START + SPAN / 2 + 60)), 60, "the last point held through its bucket");
  expect_n(std::isnan(a.along(START - 1)), 1, "nothing before the first bucket");
  HostBand holed = band(START, SPAN / 4, {NAN, 40, NAN});
  expect_n((long long)std::lround(holed.along(START + SPAN / 8)), 20, "a missing point counts as 0 beside a sent one");
  expect_n(std::isnan(band(START, 300, {NAN, NAN}).along(START + 100)), 1, "no point either side: nothing");
  HostBand gap = band(START, SPAN / 2, {NAN, 40});
  HostBand ga[2] = {gap, b};
  tops = host_tops(ga, 2, END, SPAN, 10, 102);
  expect_n(tops[1][0], 30, "a missing point lifts nothing above it");
  HostBand neg = band(START, SPAN, {-5});
  tops = host_tops(&neg, 1, END, SPAN, 4, 102);
  expect_n(tops[0][0], 0, "a negative value draws nothing");

  // host_tops lands within one step of the tops along() gives in doubles at the same times (whole
  // seconds, x * span / width), on charts the size of
  // the device's at four times its size: hosts of 1-minute and 5-minute buckets,
  // with missing points, values past 0-100, and bands that start late or end early.
  {
    unsigned seed = 99;
    auto rnd = [&](int m) {
      seed = seed * 1103515245u + 12345u;
      return (int)((seed >> 8) % (unsigned)m);
    };
    int worst = 0;
    long long compared = 0, equal = 0;
    for (int trial = 0; trial < 60; trial++) {
      const long long bucket = trial % 2 ? 60 : 300;
      const int width = 2200, height = 360, n = 1 + rnd(3);
      std::vector<HostBand> bs;
      for (int k = 0; k < n; k++) {
        long long start = START - bucket * rnd(3) + (trial % 5 == 0 ? SPAN / 3 : 0);
        std::vector<double> vs;
        int count = (int)(SPAN / bucket) + 2 - (trial % 7 == 0 ? rnd(40) : 0);
        for (int i = 0; i < count; i++) vs.push_back(rnd(20) == 0 ? NAN : rnd(1300) / 10.0 - 10.0);
        bs.push_back(band(start, bucket, vs));
      }
      auto got = host_tops(bs.data(), n, END, SPAN, width, height);
      for (int x = 0; x < width; x++) {
        long long t = END - SPAN + (long long)x * SPAN / width;
        double below = 0;
        // Blank unless the bands have a point at the bucket before and the one after.
        bool from = false, to = false;
        for (const HostBand &b : bs) {
          size_t i = t < b.start ? b.values.size() : (size_t)((t - b.start) / bucket);
          if (i >= b.values.size()) continue;
          from = from || std::isfinite(b.values[i]);
          to = to || std::isfinite(b.values[std::min(i + 1, b.values.size() - 1)]);
        }
        for (int k = 0; k < n; k++) {
          double v = bs[k].along(t);
          v = from && to && std::isfinite(v) ? std::min(std::max(v, 0.0), 100.0) : 0.0;
          below = std::min(below + v, 100.0);
          int want = (int)std::lround(below / 100.0 * (height - 2));
          int d = std::abs(got[k][x] - want);
          worst = std::max(worst, d);
          compared++;
          equal += d == 0;
        }
      }
    }
    expect_n(worst <= 1, 1, "host_tops within one step of along's tops");
    expect_n(equal * 100 >= compared * 99, 1, "host_tops equal to along's tops at 99% of sub-columns or more");
  }

  // The swap line: its height where the host sent a point, -1 elsewhere.
  auto ys = host_line(band(START + SPAN / 2, SPAN / 2, {50}), END, SPAN, 10, 102);
  expect_n(ys[0], -1, "no swap point before it started");
  expect_n(ys[9], 50, "swap height");

  // A host that was off for a while: blank from its last point to its next, at the full height up
  // to them, never a slope down to the floor (the web page's _runs).
  {
    HostBand on_off[2] = {band(START, SPAN / 6, {40, 40, NAN, NAN, 40, 40}), band(START, SPAN / 6, {20, 20, NAN, NAN, 20, 20})};
    auto cut = host_tops(on_off, 2, END, SPAN, 60, 102);
    std::string drawn, line;
    for (int x = 0; x < 60; x += 5) drawn += std::to_string(cut[0][x]) + "/" + std::to_string(cut[1][x]) + " ";
    expect(drawn, "40/60 40/60 0/0 0/0 0/0 0/0 0/0 0/0 40/60 40/60 40/60 40/60 ", "a chart blank while the host was off");
    for (int y : host_line(on_off[1], END, SPAN, 12, 102)) line += std::to_string(y) + " ";
    expect(line, "20 20 -1 -1 -1 -1 -1 -1 20 20 20 20 ", "the swap line cut there too");
  }
  expect_n(span_seconds("24h"), 86400, "span 24h");
  expect_n(span_seconds("7d"), 6 * 3600, "an unknown span is 6 h");

  // Busiest first, as sorted_hosts: by the latest CPU busy or memory used, no figures last, ties
  // by name.
  auto host = [&](const char *name, double cpu, double mem) {
    Host h;
    h.host = name;
    h.cpu[0] = band(START, 300, {NAN, cpu});
    h.mem[0] = band(START, 300, {mem, NAN});
    return h;
  };
  std::vector<Host> busy = {host("host30", 30, 50), host("host10", 30, 80), host("host9", 70, 20), host("host21", NAN, NAN)};
  auto order_of = [](std::vector<Host> hs) {
    std::string s;
    for (const Host &h : hs) s += h.host + " ";
    return s;
  };
  std::vector<Host> by = busy;
  sort_hosts(by, "cpu");
  expect(order_of(by), "host9 host10 host30 host21 ", "busiest cpu first, ties by name, no figures last");
  by = busy;
  sort_hosts(by, "mem");
  expect(order_of(by), "host10 host30 host9 host21 ", "busiest memory first (its latest point)");
  std::vector<Host> off = busy;
  off[2].reporting = false;  // host9, the busiest when it was last heard from
  off[1].reporting = false;  // host10, holding the most memory then
  by = off;
  sort_hosts(by, "cpu");
  expect(order_of(by), "host30 host9 host10 host21 ", "by cpu, a host that is off after the ones that are on");
  by = off;
  sort_hosts(by, "mem");
  expect(order_of(by), "host30 host9 host10 host21 ", "by memory, a host that is off after the ones that are on");
  by = off;
  sort_hosts(by, "name");
  expect(order_of(by), "host9 host10 host21 host30 ", "by name, a host that is off keeps its place");

  // Its figures: off in place of both, and no swap; its last ones while it is on.
  Host quiet = busy[0];
  quiet.swap = band(START, 300, {9, NAN});
  expect(cpu_figure(quiet) + " " + mem_figure(quiet) + " " + swap_figure(quiet), "30% 50% 9%", "on: its latest figures");
  quiet.reporting = false;
  expect(cpu_figure(quiet) + " " + mem_figure(quiet) + " [" + swap_figure(quiet) + "]", "off off []", "off: no old figure");
  expect(swap_figure(busy[0]), "", "on, with no swap sent");
  std::vector<Host> old = busy;
  old[2].cpu[0].since = START + 301;  // host9's processor stopped arriving; its memory goes on
  by = old;
  sort_hosts(by, "cpu");
  expect(order_of(by), "host10 host30 host9 host21 ", "by cpu, one whose cpu stopped after the ones with a figure");
  expect(cpu_figure(old[2]) + " " + mem_figure(old[2]), "– 20%", "... no cpu figure, its memory's still");
  by = busy;
  sort_hosts(by, "name");
  expect(order_of(by), "host9 host10 host21 host30 ", "by name");
  expect(host_sort("disk"), "name", "an unknown sort is by name");
  expect(host_span("2h"), "6h", "an unknown span is 6 h");
  expect(host_span("24h"), "24h", "a known span");

  // A span button: the next read asks for it; reading until an answer for it comes.
  hosts_read().span = "6h";
  hosts_pick_span("24h");
  expect(hosts_read().asked_span, "24h", "asked span");
  expect_n(hosts_read().loading, 1, "reading the new span");
  hosts_pick_span("6h");
  expect_n(hosts_read().loading, 0, "the span shown: nothing to read");
  hosts_pick_span("7d");
  expect(hosts_read().asked_span, "6h", "an unknown span asks for 6 h");

  // The host buttons: short names in name order; a tap hides, a second shows; kept as csv.
  std::vector<Host> named = {host("host10.example.net", 1, 1), host("host9.example.net", 1, 1)};
  std::vector<std::string> names = host_names(named);
  expect(names[0] + " " + names[1], "host9 host10", "buttons in name order, short names");
  std::vector<std::string> hidden;
  toggle_hidden(hidden, "host10");
  toggle_hidden(hidden, "host20");
  expect_n(is_hidden(hidden, "host10"), 1, "hidden");
  toggle_hidden(hidden, "host10");
  expect_n(is_hidden(hidden, "host10"), 0, "shown again");
  expect(hidden_csv(hidden), "host20", "kept as csv");
  auto back = hidden_from_csv("host10,,host20,host10");
  expect(hidden_csv(back), "host10,host20", "read back, empties and repeats dropped");
  expect_n(hidden_from_csv("").size(), 0, "nothing hidden");

  // The host buttons' row: their usual padding where they fit, less where they do not, then the
  // names cut; never wider than the room they have.
  auto taken = [](const std::vector<int> &w, HostButtonFit f) {
    int sum = ((int)w.size() - 1) * HOST_BUTTON_GAP;
    for (int x : w) sum += std::min(x, f.name_max) + 2 * (f.pad + HOST_BUTTON_BORDER);
    return sum;
  };
  std::vector<int> six_names(6, 40), nine_names = {57, 55, 61, 32, 28, 36, 34, 36, 37}, nine_long(9, 90);
  expect_n(host_button_fit(six_names, 629).pad, HOST_BUTTON_PAD, "six hosts: the usual padding");
  expect_n(taken(nine_names, {HOST_BUTTON_PAD, 61}) > 629, 1, "nine hosts do not fit with it");
  HostButtonFit nine_fit = host_button_fit(nine_names, 629);
  expect_n(nine_fit.name_max, 61, "nine hosts: every name whole");
  expect_n(taken(nine_names, nine_fit) <= 629, 1, "nine hosts fit with less");
  HostButtonFit long_fit = host_button_fit(nine_long, 629);
  expect_n(long_fit.pad, HOST_BUTTON_PAD_MIN, "nine long names: the least padding");
  expect_n(taken(nine_long, long_fit) <= 629 && long_fit.name_max > 40, 1, "nine long names cut to fit");
  expect_n(host_button_fit({}, 629).pad, HOST_BUTTON_PAD, "no hosts");
  expect_n(host_button_fit(nine_long, 10).name_max, 0, "no room at all");

  // The rows share y 160..768 (the bottom border): six hosts get 101 px rows with 65 px charts;
  // HOSTS_MAX still fit with the smallest charts; one host's charts stop at HOST_CHART_MAX_H.
  // The names as wide as the longest shown, the charts sharing the rest to the row's edge.
  HostColumns short_names = host_columns(48, 1256);
  expect_n(short_names.name_w, 48, "names as wide as the longest");
  expect_n(short_names.cpu_x, 48 + HOST_NAME_GAP, "cpu after the names");
  expect_n(short_names.chart_w, (1256 - 48 - HOST_NAME_GAP - HOST_CHART_GAP) / 2, "the charts share the rest");
  expect_n(short_names.mem_x + short_names.chart_w <= 1256, 1, "mem inside the row");
  expect_n(1256 - (short_names.mem_x + short_names.chart_w) <= 1, 1, "mem to the row's edge");
  HostColumns tiny = host_columns(5, 1256);
  expect_n(tiny.name_w, HOST_NAME_MIN_W, "a one-letter name keeps the least");
  expect_n(tiny.chart_w, (1256 - HOST_NAME_MIN_W - HOST_NAME_GAP - HOST_CHART_GAP) / 2, "a one-letter name: the charts share the rest");
  expect_n(host_columns(48, 1600).chart_w, HOST_CHART_MAX_W, "a chart is at most HOST_CHART_MAX_W");
  HostColumns long_name = host_columns(900, 1256);
  expect_n(long_name.chart_w, 1256 / 3, "a long name leaves the charts their least");
  expect_n(long_name.mem_x + long_name.chart_w, 1256, "and the row still ends on the edge");

  HostRowLayout six = host_row_layout(6, 160, 768, 28, HOST_CHART_MAX_H);
  expect_n(six.pitch, 101, "six rows' pitch");
  expect_n(six.chart_h, 65, "six rows' charts");
  HostRowLayout nine = host_row_layout(HOSTS_MAX, 160, 768, 28, HOST_CHART_MAX_H);
  expect_n(nine.chart_h, 31, "nine rows' charts");
  expect_n(160 + (int)HOSTS_MAX * nine.pitch <= 768, 1, "nine rows fit");
  HostRowLayout one = host_row_layout(1, 160, 768, 28, HOST_CHART_MAX_H);
  expect_n(one.chart_h, HOST_CHART_MAX_H, "one row's charts at the most");
  HostRowLayout no_rows = host_row_layout(0, 160, 768, 28, HOST_CHART_MAX_H);
  expect_n(no_rows.chart_h, HOST_CHART_MAX_H, "no rows: as one");

  if (failures) {
    std::printf("test_host_view: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("host_view: all passed\n");
  return 0;
}
