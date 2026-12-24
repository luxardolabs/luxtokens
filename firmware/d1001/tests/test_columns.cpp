// columns.h: a table's columns sized from what they hold, the elastic one taking the rest.
#include <cstdio>
#include <string>

#include "../common/d1001/columns.h"

using namespace luxtokens_ui;

static int failures = 0;
static void expect_n(long long got, long long want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %lld, want %lld\n", what, got, want);
    failures++;
  }
}
static void expect_s(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got \"%s\", want \"%s\"\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

int main() {
  int x[6], w[6];

  // The tools table: a name and five figures in 616 px. The figures take their text's width, the
  // name the rest, so "mcp__luxpm__luxpm_list_issues" (300 px) shows whole.
  const int tools[6] = {300, 50, 95, 60, 70, 80};
  fit_columns(tools, 6, 0, 616, 20, 80, x, w);
  expect_n(w[0], 616 - 100 - (50 + 95 + 60 + 70 + 80), "the name takes what the figures leave");
  expect_n(x[1], w[0] + 20, "the first figure after the name and a gap");
  expect_n(w[1], 50, "a figure as wide as its widest text");
  expect_n(x[5] + w[5], 616, "the last column ends on the edge");

  // A middle elastic column (sessions' REPO): the columns after it sit at the right.
  const int sess[4] = {80, 200, 60, 70};
  fit_columns(sess, 4, 1, 1256, 20, 80, x, w);
  expect_n(x[0], 0, "first at the left");
  expect_n(w[1], 1256 - 60 - 80 - 60 - 70, "the elastic middle takes the rest");
  expect_n(x[3] + w[3], 1256, "the last ends on the edge");

  // Figures too wide for the table: the elastic keeps its least, the figures share the rest.
  const int wide[3] = {100, 400, 400};
  fit_columns(wide, 3, 0, 616, 20, 80, x, w);
  expect_n(w[0], 80, "the elastic keeps its least");
  expect_n(w[1] + w[2] <= 616 - 40 - 80 + 1, 1, "the figures fit what is left");
  expect_n(x[2] + w[2], 616, "and end on the edge");

  // No elastic column: each as wide as its text, the last to the edge.
  const int two[2] = {100, 100};
  fit_columns(two, 2, -1, 616, 20, 80, x, w);
  expect_n(w[0], 100, "no elastic: as wide as its text");
  expect_n(x[1] + w[1], 616, "no elastic: the last to the edge");

  expect_s(recolor_plain("1.8s #7D8A98 / 5.2s#"), "1.8s / 5.2s", "recolor markup dropped");
  expect_s(recolor_plain("cpu 72% #7d8a98 of 64 cores#"), "cpu 72% of 64 cores", "lower-case hex");
  expect_s(recolor_plain("plain"), "plain", "plain text kept");

  if (failures) {
    std::printf("test_columns: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("columns: all passed\n");
  return 0;
}
