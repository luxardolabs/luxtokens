// spark_chart.h stacks the 6 h spend by model family as the web page's chart does. Run with
// `make test`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/spark_chart.h"

using namespace luxtokens_ui;

static int failures = 0;

#define EXPECT(cond, what)                       \
  do {                                           \
    if (!(cond)) {                               \
      std::printf("FAIL %s\n", what);            \
      failures++;                                \
    }                                            \
  } while (0)

int main() {
  // Families and their colours, as model_family and MODEL_COLORS.
  EXPECT(model_family("claude-opus-5-5") == "opus", "opus family");
  EXPECT(model_family("claude-haiku-5-5") == "haiku", "haiku family");
  EXPECT(model_family("gpt-x") == "gpt-x", "unknown model as given");
  EXPECT(family_colour("opus") == 1 && family_colour("sonnet") == 2 && family_colour("haiku") == 3 &&
             family_colour("fable") == 4 && family_colour("gpt-x") == 5,
         "family colours");

  // Two models of one family are one band; the biggest family is at the bottom.
  auto bands = spark_bands({"claude-haiku-5-5", "claude-opus-5-5", "claude-opus-4-1"},
                           {{1, 1, 1}, {2, 2, 2}, {1, 0, 0}}, 3);
  EXPECT(bands.size() == 2, "two families");
  EXPECT(bands[0].family == "opus" && bands[0].colour == 1, "biggest at the bottom");
  EXPECT(bands[0].usd[0] == 3 && bands[0].usd[1] == 2, "a family's models are added");
  EXPECT(std::fabs(bands[0].total() - 7) < 1e-9, "band total");

  // An unknown bucket draws as 0 and makes the band's total unknown.
  auto unknown = spark_bands({"claude-opus-5-5"}, {{1, NAN, 2}}, 3);
  EXPECT(unknown[0].drawn(1) == 0, "unknown bucket drawn as 0");
  EXPECT(std::isnan(unknown[0].total()), "unknown bucket: total unknown");

  // More than SPARK_MAX_BANDS families: the smallest merge into one grey "other".
  auto many = spark_bands({"a", "b", "c", "d", "e", "f", "g"},
                          {{7}, {6}, {5}, {4}, {3}, {2}, {1}}, 1);
  EXPECT((int)many.size() == SPARK_MAX_BANDS, "capped at the maximum");
  EXPECT(many.back().family == "other" && many.back().colour == 5, "merged band is other, grey");
  EXPECT(many.back().usd[0] == 3 + 2 + 1, "other holds the rest");

  // Stacking: each top is its band plus every band below; the highest bucket fills the height.
  auto two = spark_bands({"claude-opus-5-5", "claude-haiku-5-5"}, {{4, 2}, {2, 0}}, 2);
  auto tops = spark_tops(two, 2, 3, 12);  // height 12: tops span 0..10
  EXPECT(tops[1][0] == 10, "peak bucket fills the span");
  EXPECT(tops[0][0] == 7, "lower band's top at 4/6 of the span");  // 4/6*10 = 6.67 -> 7
  EXPECT(tops[1][2] == 3 && tops[0][2] == 3, "last bucket: haiku adds nothing");  // 2/6*10
  EXPECT(tops[1][1] == 7, "midpoint interpolates");  // (6+2)/2 = 4 -> 6.67 -> 7

  // No spend: everything at the bottom; no buckets or no room: nothing drawn.
  auto zero = spark_tops(spark_bands({"claude-opus-5-5"}, {{0, 0}}, 2), 2, 4, 10);
  EXPECT(zero[0][0] == 0 && zero[0][3] == 0, "no spend, flat");
  EXPECT(spark_tops(two, 0, 4, 10)[0][0] == 0, "no buckets");

  // Colours mixed as the web's color-mix.
  EXPECT(mix_rgb(0xff0000, 0x0000ff, 0.25) == 0x4000bf, "a quarter of red over blue");
  EXPECT(mix_rgb(0x123456, 0x000000, 1.0) == 0x123456, "all of a");
  EXPECT(mix256(0xc8c8c8, 0x000000, 256) == 0xc8c8c8 && mix256(0xc8c8c8, 0x000000, 0) == 0, "mix256's ends");

  // The smooth curve: through every bucket, never past a bucket's neighbours (no dip below 0 at a
  // spike's foot, no rise past its peak), flat where the values are flat, and smooth (not a straight
  // line) between buckets that rise.
  {
    std::vector<double> y = {0, 0, 10, 0, 0, 3, 6, 9};
    std::vector<double> m = monotone_tangents(y);
    bool through = true, within = true;
    for (size_t k = 0; k < y.size(); k++) through = through && std::fabs(monotone_at(y, m, (double)k) - y[k]) < 1e-9;
    for (int s = 0; s <= 700; s++) {
      double pos = s / 100.0;
      size_t k = (size_t)pos;
      if (k + 1 >= y.size()) break;
      double v = monotone_at(y, m, pos);
      within = within && v >= std::min(y[k], y[k + 1]) - 1e-9 && v <= std::max(y[k], y[k + 1]) + 1e-9;
    }
    EXPECT(through, "the curve passes through every bucket");
    EXPECT(within, "the curve stays within each pair of buckets: no overshoot below 0 or past a peak");
    EXPECT(monotone_at(y, m, 0.5) == 0, "flat where the buckets are flat");
    double mid = monotone_at(y, m, 1.25), straight = 2.5;  // a straight line is 2.5 a quarter of the way
    EXPECT(mid > 0 && mid < 10 && std::fabs(mid - straight) > 0.5, "between rising buckets the curve is not a straight line");
  }

  // Smooth bands still stack: each band's top is at or over the one beneath it in every column.
  {
    SparkBand a, b;
    a.usd = {1, 8, 0, 5, 2};
    b.usd = {4, 0, 9, 1, 6};
    auto tops = spark_tops({a, b}, 5, 400, 100);
    bool stacked = true, inside = true;
    for (int x = 0; x < 400; x++) {
      stacked = stacked && tops[1][(size_t)x] >= tops[0][(size_t)x];
      inside = inside && tops[0][(size_t)x] >= 0 && tops[1][(size_t)x] <= 98;
    }
    EXPECT(stacked, "smooth bands stay stacked");
    EXPECT(inside, "smooth bands stay inside the chart");
  }

  if (failures) {
    std::printf("%d failed\n", failures);
    return 1;
  }
  std::printf("spark_chart: all passed\n");
  return 0;
}
