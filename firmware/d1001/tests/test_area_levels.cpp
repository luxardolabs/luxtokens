// area_levels.h: the stacked area charts' levels, fills and shading, which area_chart.h hands to
// LVGL's chart widget. Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <vector>

#include "../common/d1001/area_levels.h"

using namespace luxtokens_ui;

static int failures = 0;

#define EXPECT(cond, what)            \
  do {                                \
    if (!(cond)) {                    \
      std::printf("FAIL %s\n", what); \
      failures++;                     \
    }                                 \
  } while (0)

int main() {
  // Points: one every `px` across the width and one at its end, at least two.
  EXPECT(area_points(1256, 6) == 210, "the header spark: a point every 6 px");
  EXPECT(area_points(600, 4) == 151, "a host chart: a point every 4 px");
  EXPECT(area_points(0, 6) == 2 && area_points(5, 6) == 2 && area_points(100, 0) == 2, "at least two points");

  // The spark's levels: stacked, within 0..AREA_SCALE, the highest stacked bucket at the top.
  {
    SparkBand a, b;
    a.usd = {1, 8, 0, 5, 2};
    b.usd = {4, 0, 9, 1, 6};
    auto levels = spark_levels({a, b}, 5, 210);
    EXPECT(levels.size() == 2 && levels[0].size() == 210 && levels[1].size() == 210, "a level per band per point");
    bool stacked = true, inside = true;
    int32_t peak = 0;
    for (size_t i = 0; i < 210; i++) {
      stacked = stacked && levels[1][i] >= levels[0][i];
      inside = inside && levels[0][i] >= 0 && levels[1][i] <= AREA_SCALE;
      peak = levels[1][i] > peak ? levels[1][i] : peak;
    }
    EXPECT(stacked, "each band's level at or over the one beneath it");
    EXPECT(inside, "levels within the chart");
    EXPECT(peak == AREA_SCALE, "the highest stacked bucket reaches the top");
    // A refund or unknown bucket draws as nothing; no spend at all: everything on the floor.
    auto none = spark_levels(spark_bands({"claude-opus-5-5"}, {{0, 0}}, 2), 2, 10);
    EXPECT(none[0] == std::vector<int32_t>(10, 0), "no spend: on the floor");
    auto refund = spark_levels(spark_bands({"claude-opus-5-5", "claude-haiku-5-5"}, {{10.0}, {-5.0}}, 1), 1, 10);
    EXPECT(refund[1][0] == refund[0][0], "a refund adds nothing");
  }

  // Host tops and lines as levels: the same numbers; a line's missing point is not drawn.
  {
    auto levels = area_from_tops({{0, 5000, AREA_SCALE}});
    EXPECT(levels.size() == 1 && levels[0] == std::vector<int32_t>({0, 5000, AREA_SCALE}), "tops carried over");
    auto line = area_line({-1, 0, 2500, -1});
    EXPECT(line == std::vector<int32_t>({AREA_NONE, 0, 2500, AREA_NONE}), "a line's gaps are no points");
  }

  // What the chart draws of a level: no line along the floor where there is nothing, but a curve
  // still comes down to it.
  {
    auto shown = area_shown({0, 0, 0, 40, 0, 0, 0, 0, 7});
    EXPECT(shown[0] == AREA_NONE && shown[1] == AREA_NONE, "a run on the floor draws nothing");
    EXPECT(shown[2] == 0 && shown[4] == 0, "a floor point beside a rise stays: the curve comes down to it");
    EXPECT(shown[3] == 40 && shown[8] == 7, "points above the floor stay");
    EXPECT(shown[5] == AREA_NONE && shown[6] == AREA_NONE, "back on the floor: nothing");
    EXPECT(shown[7] == 0, "the floor point before the last rise stays");
    EXPECT(area_shown({-3, 5})[0] == 0, "nothing below the floor");
  }

  // A band shows where it rises over the band below it.
  {
    std::vector<int32_t> below = {10, 20, 30}, same = {10, 20, 30}, over = {10, 25, 30};
    EXPECT(!area_band_shows(same, &below), "a band with nothing of its own does not show");
    EXPECT(area_band_shows(over, &below), "a band with something of its own shows");
    EXPECT(area_band_shows(below, nullptr), "the lowest band over the floor shows");
    EXPECT(!area_band_shows({0, 0}, nullptr), "the lowest band on the floor does not show");
  }

  // The fade: full colour at the chart's top row, GRAD_BASE_256 of it at the bottom, by height in
  // the chart (a tall column and a short one match at one height, so they meet without a seam).
  {
    const uint32_t A = 0xc8c8c8, BG = 0x000000;
    EXPECT(area_fade(A, BG, 99, 100) == A, "the top row: the band's colour");
    EXPECT(area_fade(A, BG, 0, 100) == mix256(A, BG, GRAD_BASE_256), "the bottom row: GRAD_BASE of it");
    EXPECT(((area_fade(A, BG, 60, 100) >> 16) & 0xff) > ((area_fade(A, BG, 20, 100) >> 16) & 0xff),
           "higher is brighter");
    EXPECT(area_fade(A, BG, -5, 100) == area_fade(A, BG, 0, 100) && area_fade(A, BG, 500, 100) == A,
           "held to the chart");
    EXPECT(area_fade(A, BG, 0, 1) == A, "a chart one row tall: the colour");
  }

  // The halo over a band's edge: in each column, the highest point of the discs of radius r centred
  // on the edge within reach; nothing where the column has no edge.
  {
    const int32_t N = AREA_NONE;
    auto near = [](float a, float b) { return std::fabs(a - b) < 1e-3f; };
    std::vector<float> flat = area_halo_reach(std::vector<int32_t>(20, 50), 5.0f);
    bool all = flat.size() == 20;
    for (float f : flat) all = all && near(f, 45.0f);
    EXPECT(all, "a flat edge: the halo reaches r above it in every column");
    std::vector<int32_t> spike(20, 50);
    spike[10] = 30;
    std::vector<float> s = area_halo_reach(spike, 5.0f);
    EXPECT(near(s[10], 25.0f), "the spike's own column: r above it");
    EXPECT(near(s[12], 30.0f - std::sqrt(21.0f)), "two columns beside it: its disc's height there");
    EXPECT(near(s[15], 30.0f), "five columns beside it: its disc's edge");
    EXPECT(near(s[16], 45.0f), "past its reach: the column's own");
    std::vector<int32_t> gap = {50, 50, N, N, N, N, N, N, N, 50};
    std::vector<float> g = area_halo_reach(gap, 2.0f);
    EXPECT(g[2] == AREA_HALO_NONE && g[8] == AREA_HALO_NONE, "no edge in the column: no halo");
    EXPECT(near(g[1], 48.0f), "an edge's last column: its own disc");
    EXPECT(area_halo_reach({}, 5.0f).empty(), "no columns");
    // A row's cover: the part of the pixel (y .. y + 1) at or below the reach.
    EXPECT(area_halo_cover(45.0f, 44) == 0 && area_halo_cover(45.0f, 45) == 256, "whole rows out and in");
    EXPECT(area_halo_cover(44.5f, 44) == 128, "half a row");
    EXPECT(area_halo_cover(AREA_HALO_NONE, 44) == 0, "no halo covers nothing");
  }

  // A chart's paint key: the same inputs give the same key, any change another.
  {
    std::vector<std::vector<int32_t>> lv = {{1, 2, 3}, {4, 5, 6}};
    std::vector<uint32_t> cs = {0x112233, 0x445566};
    std::vector<int32_t> dash = {7, 8, 9};
    uint64_t k = area_paint_key(100, 40, lv, cs, false, 0x101010, 0xe8a54b, &dash, 0xc670c0);
    EXPECT(k == area_paint_key(100, 40, lv, cs, false, 0x101010, 0xe8a54b, &dash, 0xc670c0), "the same inputs");
    auto lv2 = lv;
    lv2[1][2] = 7;
    EXPECT(k != area_paint_key(100, 40, lv2, cs, false, 0x101010, 0xe8a54b, &dash, 0xc670c0), "a level");
    EXPECT(k != area_paint_key(101, 40, lv, cs, false, 0x101010, 0xe8a54b, &dash, 0xc670c0), "the width");
    EXPECT(k != area_paint_key(100, 41, lv, cs, false, 0x101010, 0xe8a54b, &dash, 0xc670c0), "the height");
    EXPECT(k != area_paint_key(100, 40, lv, {0x112233, 0x445567}, false, 0x101010, 0xe8a54b, &dash, 0xc670c0),
           "a colour");
    EXPECT(k != area_paint_key(100, 40, lv, cs, true, 0x101010, 0xe8a54b, &dash, 0xc670c0), "the fade");
    EXPECT(k != area_paint_key(100, 40, lv, cs, false, 0x101011, 0xe8a54b, &dash, 0xc670c0), "the background");
    EXPECT(k != area_paint_key(100, 40, lv, cs, false, 0x101010, 0, &dash, 0xc670c0), "the glow");
    EXPECT(k != area_paint_key(100, 40, lv, cs, false, 0x101010, 0xe8a54b, nullptr, 0xc670c0), "no dashed line");
    EXPECT(k != area_paint_key(100, 40, lv, cs, false, 0x101010, 0xe8a54b, &dash, 0xc670c1), "the dash's colour");
    EXPECT(area_paint_key(100, 40, {{1, 2}, {3}}, cs, false, 0, 0, nullptr, 0) !=
               area_paint_key(100, 40, {{1}, {2, 3}}, cs, false, 0, 0, nullptr, 0),
           "the same values split between bands another way");
  }



  if (failures) {
    std::printf("%d failed\n", failures);
    return 1;
  }
  std::printf("area_levels: all passed\n");
  return 0;
}
