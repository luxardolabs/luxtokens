// breakdown_view.h builds TODAY BY's bars and a bar's detail as the web page's "today by" section
// does (bar_row, _shares, model_color). Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/breakdown_view.h"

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
  std::vector<BreakdownRow> rows = {{"luxtokens", 412.5}, {"luxwx", 165.0}, {"luxpm", 82.5}};
  auto bars = bar_lines(rows, 16);
  expect_n(bars.size(), 3, "a bar per row");
  expect(bars[0].label, "luxtokens", "label");
  expect(bars[0].usd, "$412.50", "spend");
  expect(bars[0].pct, "62%", "share, whole percent (62.5 rounds to even)");
  expect_n(std::lround(bars[1].percent), 25, "share kept as a number");
  expect_n(bars[0].colour, 1, "the first row in its slice's colour, --m-1");
  expect_n(bars[2].colour, 3, "the third row in --m-3");

  // Each row in its slice's colour by rank, whatever the dimension: two models of one family are
  // two slices, never one colour twice.
  bars = bar_lines({{"claude-opus-5-5", 9}, {"claude-opus-4-7", 3}, {"claude-haiku-5-5", 1}}, 16);
  expect_n(bars[0].colour, 1, "first model --m-1");
  expect_n(bars[1].colour, 2, "a second opus --m-2, not opus's colour again");
  // Past the four slices every row is the "other" slice's colour.
  std::vector<BreakdownRow> six = {{"a", 6}, {"b", 5}, {"c", 4}, {"d", 3}, {"e", 2}, {"f", 1}};
  bars = bar_lines(six, 16);
  expect_n(bars[3].colour, 4, "fourth row --m-4");
  expect_n(bars[4].colour, 5, "fifth row in the other slice's --m-5");
  expect_n(bars[5].colour, 5, "sixth row in --m-5");

  // The donut: the four largest a slice each, the rest one "other" slice, fractions of the whole.
  DonutView dv = donut_view(six);
  expect_n(dv.slices.size(), 5, "four slices and other");
  expect_n(std::lround(dv.slices[0].fraction * 1000), 286, "first slice 6/21");
  expect_n(dv.slices[0].colour, 1, "first slice --m-1");
  expect_n(std::lround(dv.slices[4].fraction * 1000), 143, "other is e+f, 3/21");
  expect_n(dv.slices[4].colour, 5, "other --m-5");
  expect(dv.total, "$21.00", "the day's total in the middle");
  // Four rows or fewer: no other slice.
  dv = donut_view(rows);
  expect_n(dv.slices.size(), 3, "a slice per row");
  // The row the server merged a long split's tail into is the other slice, whatever its place.
  dv = donut_view({{"a", 5}, {"b", 3}, {"other", 12, 9}});
  expect_n(dv.slices.size(), 3, "two values and the rest");
  expect_n(dv.slices[2].colour, 5, "the server's merged row in the other colour");
  expect_n(std::lround(dv.slices[2].fraction * 1000), 600, "the merged row's share, 12/20");
  // One value: a whole ring.
  dv = donut_view({{"claude-opus-5-5", 9}});
  expect_n(dv.slices.size(), 1, "one slice");
  expect_n(std::lround(dv.slices[0].fraction * 1000), 1000, "the whole ring");
  // An unknown amount: no slices (the ring in its track), the total unknown, as the shares are.
  dv = donut_view({{"a", 5}, {"b", NAN}});
  expect_n(dv.slices.size(), 0, "no slices of a hidden total");
  expect(dv.total, "–", "total unknown");
  // Nothing spent: no slices.
  dv = donut_view({});
  expect_n(dv.slices.size(), 0, "no rows, no slices");
  dv = donut_view({{"a", 0}, {"b", 0}});
  expect_n(dv.slices.size(), 0, "zero spend, no slices");
  expect(dv.total, "$0.00", "zero total");
  // The list's type: a few rows large, a long list smaller.
  expect_n(list_size(3, 636), LIST_LARGE, "three rows in the body: large");
  expect_n(list_size(8, 636), LIST_LARGE, "eight rows of 79 px: large");
  expect_n(list_size(9, 636), LIST_MEDIUM, "nine rows of 70 px: medium");
  expect_n(list_size(14, 636), LIST_MEDIUM, "fourteen rows of 45 px: medium");
  expect_n(list_size(16, 636), LIST_SMALL, "sixteen rows of 39 px: small");
  expect_n(list_size(0, 636), LIST_LARGE, "no rows: large");

  // The donut's side: the body's height when the list needs little, smaller for a wide list, never
  // under the floor.
  expect_n(donut_side(1256, 636, 400, 40), 636, "a narrow list leaves the donut the body's height");
  expect_n(donut_side(1256, 636, 640, 40), 576, "a wide list takes its width from the donut");
  expect_n(donut_side(1256, 636, 1000, 40), DONUT_MIN_SIDE, "never under the floor");
  expect_n(donut_side(1256, 300, 1000, 40), 300, "never taller than the body");

  // Stepping through the dimensions: the page's show time split evenly across the seven, every
  // BREAKDOWN_STEP_MS when it has none, never quicker than BREAKDOWN_STEP_MIN_MS.
  expect_n(breakdown_step_ms(56), 8000, "56 s across seven: 8 s each");
  expect_n(breakdown_step_ms(70), 10000, "70 s: 10 s each");
  expect_n(breakdown_step_ms(0), BREAKDOWN_STEP_MS, "no show time: the default step");
  expect_n(breakdown_step_ms(7), BREAKDOWN_STEP_MIN_MS, "a short show time: never quicker than the floor");

  // The page comes up on repo, stepping; each step is due a step after the last, in toggle order,
  // round from user to repo.
  breakdown_read().by = "effort";
  breakdown_step_start(1000);
  expect(breakdown_read().by, "repo", "the page comes up on repo");
  expect_n(breakdown_step_due(8999, 8000, false), 0, "not yet");
  expect_n(breakdown_step_due(9000, 8000, false), 1, "a step after it came up");
  expect(breakdown_read().by, "host", "the next dimension");
  expect_n(breakdown_read().loading, 1, "never answered: being read");
  // An answer for a split not shown is kept, and shows at once, with its own time, when it comes up.
  BreakdownRead ahead;
  ahead.rows = {{"opus", 9}};
  ahead.read_at = "2026-12-25T20:13:01Z";
  breakdown_answered("model", ahead);
  expect(breakdown_read().by, "host", "the split shown stays");
  expect_n(breakdown_read().rows.size(), 0, "... with its own rows");
  expect_n(breakdown_step_due(16999, 8000, false), 0, "a step from the last step, not the start");
  expect_n(breakdown_step_due(17000, 8000, false), 1, "the next step");
  expect(breakdown_read().by, "model", "in toggle order");
  expect_n(breakdown_read().rows.size(), 1, "the rows read ahead");
  expect(breakdown_read().read_at, "2026-12-25T20:13:01Z", "... and when they were read");
  expect_n(breakdown_read().loading, 0, "... not being read");
  breakdown_failed("host");
  expect_n(breakdown_read().stale, 0, "another split's failed read is not this one's");
  breakdown_failed("model");
  expect_n(breakdown_read().stale, 1, "its own is");
  breakdown_read().by = "user";
  expect_n(breakdown_step_due(25000, 8000, false), 1, "past user");
  expect(breakdown_read().by, "repo", "round to repo");
  expect(breakdown_next(), "host", "the split to read ahead");
  expect(breakdown_next(true), "", "held: none, as none comes up");
  // Held (a detail, a pop-up, the pause button): no step, and the held time is not owed.
  expect_n(breakdown_step_due(40000, 8000, true), 0, "held: no step");
  expect_n(breakdown_step_due(40001, 8000, false), 0, "let go: a whole step from now");
  expect_n(breakdown_step_due(48001, 8000, false), 1, "then the step");
  // A tick that comes late does not put the later steps off; one more than a step late does.
  breakdown_step_start(200000);
  expect_n(breakdown_step_due(205000, 4285, false), 1, "due at 4.285 s, seen at 5");
  expect_n(breakdown_step_due(208000, 4285, false), 0, "8.57 s is not yet");
  expect_n(breakdown_step_due(209000, 4285, false), 1, "... seen at 9, not 10");
  expect_n(breakdown_step_due(230000, 4285, false), 1, "the loop held for 21 s: one step");
  expect_n(breakdown_step_due(234000, 4285, false), 0, "... and a whole step until the next");
  expect_n(breakdown_step_due(234285, 4285, false), 1, "then it");
  // A tap on a dimension stops the stepping until the page comes up again.
  breakdown_pick("mcp");
  expect_n(breakdown_step_due(90000, 8000, false), 0, "a tap stops it");
  expect(breakdown_read().by, "mcp", "the tapped dimension stays");
  breakdown_step_start(100000);
  expect_n(breakdown_step_due(108000, 8000, false), 1, "stepping again once the page comes up");

  // A row that spent nothing takes no slice.
  dv = donut_view({{"a", 4}, {"b", 0}});
  expect_n(dv.slices.size(), 1, "a zero row has no slice");

  // One unknown amount: every share is unknown, as _shares (no bar of a hidden total).
  bars = bar_lines({{"a", 5}, {"b", NAN}}, 16);
  expect(bars[0].pct, "–", "share unknown with an unknown part");
  expect(bars[1].usd, "–", "unknown spend");
  expect_n(std::isnan(bars[0].percent), 1, "no fill");

  // More rows than the page holds: the last line counts the rest and what they spent.
  std::vector<BreakdownRow> many;
  for (int i = 0; i < 20; i++) many.push_back({"r" + std::to_string(i), 1.0});
  bars = bar_lines(many, 16);
  expect_n(bars.size(), 16, "held to the page");
  expect_n(bars.back().more, 1, "closing line");
  expect(bars.back().label, "+5 more", "rows left off");
  expect(bars.back().usd, "$5.00", "what they spent");
  expect(bars[0].pct, "5%", "shares are of every row, shown or not");

  // The dimension the page asks for.
  expect(breakdown_dim("mcp"), "mcp", "a known dimension");
  expect(breakdown_dim("user"), "user", "the user split (docs/API.md by=user)");
  expect(breakdown_dim("repo&x=1"), "repo", "anything else is repo");

  // A dimension button: the split changes, the old bars and any detail go, a read is pending.
  breakdown_read().rows = rows;
  breakdown_read().detail_label = "luxwx";
  breakdown_pick("effort");
  expect(breakdown_read().by, "effort", "picked split");
  expect_n(breakdown_read().rows.size(), 0, "old bars gone");
  expect(breakdown_read().detail_label, "", "detail closed");
  expect_n(breakdown_read().loading, 1, "reading");
  breakdown_pick("bogus");
  expect(breakdown_read().by, "repo", "an unknown split is repo");

  // The detail.
  auto d = bar_detail(rows, "repo", 1);
  expect(d[0].first, "repo", "detail names the dimension");
  expect(d[0].second, "luxwx", "detail label");
  expect(d[1].second, "$165.00", "detail spend");
  expect(d[2].second, "25.0% of today", "detail share to one place");
  expect(d[3].second, "2 of 3", "detail rank");
  expect_n(find_bar(rows, "luxpm"), 2, "found again");
  expect_n(find_bar(rows, "gone"), -1, "gone");

  if (failures) {
    std::printf("test_breakdown_view: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("breakdown_view: all passed\n");
  return 0;
}
