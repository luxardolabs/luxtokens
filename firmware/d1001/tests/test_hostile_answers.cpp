// What a broken or hostile server answer does to the OVERVIEW: the spark stays inside its chart
// and its memory, figures round and bound as the web page's, the share bar is the web page's.
// Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/spark_chart.h"
#include "../common/d1001/usage_format.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(bool ok, const std::string &what) {
  if (!ok) {
    std::printf("FAIL %s\n", what.c_str());
    failures++;
  }
}

static void expect_str(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

static int highest_top(const std::vector<std::vector<int>> &tops) {
  int worst = 0;
  for (const auto &b : tops)
    for (int t : b) worst = std::max(worst, t);
  return worst;
}

static int lowest_top(const std::vector<std::vector<int>> &tops) {
  int least = 0;
  for (const auto &b : tops)
    for (int t : b) least = std::min(least, t);
  return least;
}

int main() {
  const int W = 1184, H = 224;  // a spark chart's size

  // A refund bucket (negative spend) draws nothing, and nothing leaves the chart.
  {
    auto bands = spark_bands({"claude-opus-5-5", "claude-haiku-5-5"}, {{10.0}, {-5.0}}, 1);
    auto tops = spark_tops(bands, 1, W, H);
    expect(highest_top(tops) <= H - 2, "negative bucket: tops within the chart");
    expect(lowest_top(tops) >= 0, "negative bucket: no top below the floor");
  }
  // An infinite or NaN bucket (JSON 1e999 parses as +inf) draws as nothing.
  {
    auto bands = spark_bands({"claude-opus-5-5", "claude-haiku-5-5"}, {{INFINITY, 1.0}, {NAN, 1.0}}, 2);
    auto tops = spark_tops(bands, 2, W, H);
    expect(highest_top(tops) <= H - 2 && lowest_top(tops) >= 0, "inf bucket: tops within the chart");
    expect(tops[1][W - 1] == H - 2, "inf bucket: the finite buckets still fill the scale");
  }
  // Too many series or buckets for any real answer: refused before any per-bucket memory.
  {
    std::vector<std::string> models;
    std::vector<std::vector<double>> usd;
    for (size_t m = 0; m <= SPARK_MAX_MODELS; m++) {
      models.push_back("m" + std::to_string(m));
      usd.push_back({1.0});
    }
    expect(spark_bands(models, usd, 1).empty(), "more than SPARK_MAX_MODELS series: refused");
    expect(spark_bands({"claude-opus-5-5"}, {std::vector<double>(SPARK_MAX_BUCKETS + 1, 1.0)},
                       SPARK_MAX_BUCKETS + 1).empty(),
           "more than SPARK_MAX_BUCKETS buckets: refused");
    expect(!spark_bands({"claude-opus-5-5"}, {std::vector<double>(72, 1.0)}, 72).empty(),
           "control: 72 buckets drawn");
  }

  // Money rounds as Python formats the exact double (half to even on an exact tie).
  expect_str(usd(0.125), "$0.12", "usd(0.125) as Python");
  expect_str(usd(0.625), "$0.62", "usd(0.625) as Python");
  expect_str(usd(-0.125), "-$0.12", "usd(-0.125) as Python");
  expect_str(usd(659.02), "$659.02", "control usd(659.02)");
  expect_str(pct0(62.5), "62%", "pct0(62.5) as Python");
  expect_str(pct0(0.5), "0%", "pct0(0.5) as Python");
  expect_str(pct0(-0.4), "0%", "pct0 never -0%");
  expect_str(pct0(62.6), "63%", "control pct0(62.6)");

  // A figure past MAX_USD, or not finite, is unknown, never garbage.
  expect_str(usd(1e20), "–", "usd past MAX_USD unknown");
  expect_str(usd(INFINITY), "–", "usd(inf) unknown");
  expect_str(usd(-INFINITY), "–", "usd(-inf) unknown");
  expect_str(usd(1e9), "$1,000,000,000.00", "usd at MAX_USD shown");
  expect_str(pct0(INFINITY), "–", "pct0(inf) unknown");

  // The share bar is the web page's _shares: one unknown part makes every part unknown.
  {
    auto p = shares({6.0, NAN});
    expect(std::isnan(p[0]) && std::isnan(p[1]), "a part unknown: all unknown");
    auto q = shares({3.0, 1.0});
    expect(q[0] == 75.0 && q[1] == 25.0, "control: 75 / 25");
    auto r = shares({5.0, -1.0});  // a negative part counts in the total, its bar held to 0
    expect(r[0] == 100.0 && r[1] == 0.0, "negative part held to 0-100");
    auto z = shares({0.0, 0.0});
    expect(z[0] == 0.0 && z[1] == 0.0, "no spend: 0 each");
    auto big = shares({6e8, 6e8});
    expect(std::isnan(big[0]), "total past MAX_USD: unknown");
  }

  if (failures) {
    std::printf("%d failed\n", failures);
    return 1;
  }
  std::printf("hostile_answers: all passed\n");
  return 0;
}
