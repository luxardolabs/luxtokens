// today_view.h builds TODAY's tables as the web page's "today" section does (cache_panel,
// latency_lines, tool_lines, the code rows, the hooks line). Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/today_view.h"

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

int main() {
  // pct, as the web page's f"{value:.1f}%".
  expect(pct(94.25), "94.2%", "pct rounds as Python (94.25 is below the tie)");
  expect(pct(94.35), "94.3%", "pct 94.35");
  expect(pct(0.0), "0.0%", "pct zero");
  expect(pct(100.0), "100.0%", "pct whole");
  expect(pct(NAN), "–", "pct unknown");

  // Cache: model, read tokens (compact), hit, saved.
  TodayRead t;
  t.cache_known = true;
  t.cache = {{"claude-opus-5-5", 55534265, 94.3, 312.4}, {"claude-haiku-5-5", 238077, 71.06, NAN}};
  auto cache = cache_lines(t.cache);
  expect(cache[0].model, "opus-5-5", "cache model");
  expect_n(cache[0].model_colour, 1, "cache model colour");
  expect(cache[0].read, "55.5M", "cache read");
  expect(cache[0].hit, "94.3%", "cache hit");
  expect(cache[0].saved, "$312.40", "cache saved");
  expect(cache[1].saved, "–", "cache saved unknown (an unpriced model)");
  expect(cache_aside(t), "", "no aside without the day's totals");
  t.cache_hit = 93.71;
  t.cache_saved = 312.4;
  expect(cache_aside(t), "93.7% hit · $312.40 saved", "cache aside");

  // Latency: model, requests, p50 / p95 of first token and whole request.
  auto lat = latency_lines({{"claude-opus-5-5", 412, 640, 1810, 6100, 31900}, {"gpt-x", 3, NAN, NAN, 900, 900}});
  expect(lat[0].requests, "412", "latency requests");
  expect(lat[0].ttft_p50, "640ms", "first token p50");
  expect(lat[0].ttft_p95, "1.8s", "first token p95");
  expect(lat[0].took_p95, "31.9s", "whole request p95");
  expect(lat[1].model, "gpt-x", "a model outside the families keeps its name");
  expect_n(lat[1].model_colour, 5, "and is grey");
  expect(lat[1].ttft_p50, "–", "no first-token time reported");

  // Tools: failures as a whole percent of runs, average run, slowest.
  auto tools = tool_lines({{"Bash", 214, 3, 9, 128400, 31200}, {"Edit", 0, 1, 0, 0, NAN}, {"Read", NAN, NAN, NAN, NAN, NAN}});
  expect(tools[0].runs, "214", "tool runs");
  expect(tools[0].rejected, "3", "tool rejected");
  expect(tools[0].failed, "4%", "tool failed percent of runs");
  expect(tools[0].avg, "600ms", "tool average run");
  expect(tools[0].slowest, "31.2s", "tool slowest");
  expect(tools[1].failed, "–", "no runs: no failure rate");
  expect(tools[1].avg, "–", "no runs: no average");
  expect(tools[2].runs, "–", "unknown runs");

  // Code: lines added and removed, commits.
  auto code = code_lines({{"luxtokens", 1240, 386, 14}, {"(none)", NAN, 0, NAN}});
  expect(code[0].added, "+1.2k", "code added");
  expect(code[0].removed, "−386", "code removed");
  expect(code[0].commits, "14", "code commits");
  expect(code[1].added, "–", "unknown added, no sign");

  // Hooks.
  TodayRead h;
  expect(hooks_line(h), "hook figures unavailable right now", "hooks unknown");
  h.hooks_known = true;
  h.hook_runs = 1124;
  h.hook_ms = 6100;
  expect(hooks_line(h), "hooks today 6.1s over 1,124 runs", "hooks line");

  // percent_of, as _percent: held to 0-100, 0 for an unknown part or no whole.
  expect_n((long long)percent_of(150, 100), 100, "held to 100");
  expect_n((long long)percent_of(-5, 100), 0, "held to 0");
  expect_n((long long)percent_of(NAN, 100), 0, "unknown part");
  expect_n((long long)percent_of(5, 0), 0, "no whole");

  // Bands: few rows stretch to fill the table, each band's bar taking what its text line leaves.
  Bands three = bands(630, 3, 31, 12);
  expect_n(three.pitch, 214, "three rows share the height");
  expect_n(three.bar, 171, "their bars fill the rest of each band");
  expect_n(2 * three.pitch + 31 + three.bar, 630, "the last bar ends at the foot");
  Bands many = bands(630, 18, 31, 12);
  expect_n(many.pitch, 35, "eighteen rows share it too");
  expect_n(fade(0xe8a54b, 0x222a33, 0.6), 0x715b3d, "fade toward the track");
  expect_n(fade(0x123456, 0xffffff, 0), 0x123456, "no fade");
  expect_n(many.bar, 0, "a sliver of a bar is not drawn");
  // Rows too close for a bar need no gap under them: the last row's text ends inside the foot.
  Bands tight = bands(236, 7, 31, 14);
  expect_n(tight.bar, 0, "seven rows in 236 px: no bar");
  expect_n(6 * tight.pitch + 31 <= 236, 1, "the last row's text inside the table");
  expect_n(tight.pitch, 33, "the rows share the height, no gap kept");
  // Side bands (TODAY BY): bars beside the text, as thick as the row allows.
  Bands seven = side_bands(628, 7, 34, 14, 10);
  expect_n(seven.pitch, 89, "seven bars share the height");
  expect_n(seven.bar, 75, "each as thick as its row less the gap");
  expect_n(6 * seven.pitch + 7 + seven.bar, 616, "the last bar, centred in its row, ends inside the foot");
  Bands sixteen = side_bands(628, 16, 34, 14, 10);
  expect_n(sixteen.pitch, 39, "sixteen bars");
  expect_n(sixteen.bar, 25, "still a bar");
  Bands packed = side_bands(300, 16, 34, 14, 10);
  expect_n(packed.pitch, 34, "never closer than the text");
  expect_n(packed.bar, 20, "bar in a packed row");
  expect_n(side_bands(300, 16, 34, 30, 10).bar, 10, "never thinner than min_bar");
  Bands crowded = bands(300, 18, 31, 12);
  expect_n(crowded.pitch, 31, "rows never closer than a text line");
  expect_n(bands(630, 0, 31, 12).bar, 0, "no rows, no bars");

  auto px = [](double f) { return (long long)std::lround(f * 1000); };
  // Cache: the hit rate, held to the bar.
  Bar cb = cache_bar({"claude-opus-5-5", 1, 94.3, 1});
  expect_n(cb.n, 1, "cache bar one run");
  expect_n(px(cb.seg[0].to), 943, "cache bar is the hit rate");
  expect_n(px(cache_bar({"m", 1, 140, 1}).seg[0].to), 1000, "cache bar held to whole");
  expect_n(px(cache_bar({"m", 1, NAN, 1}).seg[0].to), 0, "cache bar unknown is empty");

  // Latency: p50 in the model's colour, on to p95 faded, against the slowest p95.
  std::vector<LatencyModel> lms = {{"a", 10, 1, 2, 5000, 60000}, {"b", 5, 1, 2, 900, 2600}};
  Bar lb = latency_bar(lms[1], lms);
  expect_n(lb.n, 2, "latency bar two runs");
  expect_n(px(lb.seg[0].to), 15, "latency p50 against the slowest p95");
  expect_n(px(lb.seg[1].to), 43, "latency p95");
  expect_n(lb.seg[1].colour, BAR_FADED, "latency p95 faded");
  expect_n(px(latency_bar(lms[0], lms).seg[1].to), 1000, "the slowest p95 fills the bar");
  std::vector<LatencyModel> no_p95 = {{"a", 1, 1, NAN, 400, NAN}};
  Bar lone = latency_bar(no_p95[0], no_p95);
  expect_n(lone.n, 1, "no p95: p50 only");
  expect_n(px(lone.seg[0].to), 1000, "no p95: p50 is the top");
  expect_n(latency_bar(no_p95[0], {{"a", 1, 1, NAN, NAN, NAN}}).n, 0, "no figures, no bar");

  // Tools: run time against the longest.
  std::vector<ToolUse> tl = {{"Bash", 214, 3, 9, 1284000, 312000}, {"Read", 388, 0, 4, 74000, 2100}};
  expect_n(px(tool_bar(tl[0], tl).seg[0].to), 1000, "longest tool fills the bar");
  expect_n(px(tool_bar(tl[1], tl).seg[0].to), 58, "tool bar against the longest");
  expect_n(tool_bar(tl[0], {{"x", 1, 0, 0, NAN, NAN}}).n, 0, "no run time, no bar");

  // Code: added then removed, against the most lines changed.
  std::vector<RepoCode> rc = {{"luxtokens", 1200, 386, 14}, {"luxpm", 18, 2, 1}, {"x", NAN, NAN, 0}};
  Bar kb = code_bar(rc[0], rc);
  expect_n(kb.n, 2, "code bar added and removed");
  expect_n(px(kb.seg[0].to), 757, "code added");
  expect_n(px(kb.seg[1].to), 1000, "code removed after it");
  expect_n(kb.seg[1].colour, BAR_WARN, "code removed in warn");
  expect_n(px(code_bar(rc[1], rc).seg[1].to), 13, "code bar against the most changed");
  expect_n(code_bar(rc[2], rc).n, 0, "unknown lines, no bar");

  if (failures) {
    std::printf("test_today_view: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("today_view: all passed\n");
  return 0;
}
