// The stacked area charts' arithmetic (the HEADER and SPARK spark, HOSTS' charts), with no LVGL in
// it so tests/ can check it; area_chart.h draws them on LVGL's chart widget. A chart is a series of
// levels per band, each a band's top stacked on the ones below it, from 0 (the chart's floor) to
// AREA_SCALE (its top), at points spread evenly across the chart.
#pragma once

#include <cmath>

#include <cstdint>
#include <vector>

#include "spark_chart.h"

namespace luxtokens_ui {

// The chart's value range: a level is 0..AREA_SCALE, fine enough that a level lands on the pixel
// the chart's height puts it at.
static const int32_t AREA_SCALE = 10000;
// A point the chart does not draw (LVGL's LV_CHART_POINT_NONE).
static const int32_t AREA_NONE = INT32_MAX;

// How many points a chart `width` px wide takes, one every `px` px: enough that a curve through
// them reads as smooth, few enough that LVGL draws each chart in milliseconds. At least 2.
inline size_t area_points(int width, int px) {
  if (px <= 0 || width <= 0) return 2;
  size_t n = (size_t)(width / px) + 1;
  return n < 2 ? 2 : n;
}

// Stacked tops measured on a chart AREA_SCALE + 2 tall (spark_tops, host_tops: 0..height - 2) as
// levels; call them with `points` for the width and AREA_LEVELS_H for the height.
static const int AREA_LEVELS_H = AREA_SCALE + 2;

inline std::vector<std::vector<int32_t>> area_from_tops(const std::vector<std::vector<int>> &tops) {
  std::vector<std::vector<int32_t>> levels(tops.size());
  for (size_t b = 0; b < tops.size(); b++) levels[b].assign(tops[b].begin(), tops[b].end());
  return levels;
}

// A line's heights (host_line: -1 where there is no point) as the chart's values.
inline std::vector<int32_t> area_line(const std::vector<int> &ys) {
  std::vector<int32_t> out(ys.size(), AREA_NONE);
  for (size_t i = 0; i < ys.size(); i++) {
    if (ys[i] >= 0) out[i] = ys[i];
  }
  return out;
}

// The spark's levels at `points` points: spark_tops' smooth stacked curves on AREA_SCALE.
inline std::vector<std::vector<int32_t>> spark_levels(const std::vector<SparkBand> &bands, size_t buckets,
                                                     size_t points) {
  return area_from_tops(spark_tops(bands, buckets, (int)points, AREA_LEVELS_H));
}

// A level as the chart draws it: AREA_NONE where it lies on the floor with the floor on both sides,
// so nothing draws a line along the bottom where there is nothing; a point on the floor next to
// one above it stays, so the curve comes down to it.
inline std::vector<int32_t> area_shown(const std::vector<int32_t> &level) {
  std::vector<int32_t> out(level.size(), AREA_NONE);
  for (size_t i = 0; i < level.size(); i++) {
    bool floor_here = level[i] <= 0;
    bool floor_before = i == 0 || level[i - 1] <= 0;
    bool floor_after = i + 1 >= level.size() || level[i + 1] <= 0;
    if (!(floor_here && floor_before && floor_after)) out[i] = level[i] < 0 ? 0 : level[i];
  }
  return out;
}

// Whether a band shows at all: some point of it above the band below it (`below`, empty for the
// floor).
inline bool area_band_shows(const std::vector<int32_t> &level, const std::vector<int32_t> *below) {
  for (size_t i = 0; i < level.size(); i++) {
    int32_t floor_v = below != nullptr && i < below->size() ? (*below)[i] : 0;
    if (level[i] > floor_v) return true;
  }
  return false;
}

// The fill's colour `up` px above the bottom of a chart `h` px tall: `colour` at the top row,
// GRAD_BASE_256 of it mixed into `back` at the bottom, the same at every column's height
// (spark_chart.h's gradient, as the web page's chart: LUXTOKENS-113).
inline uint32_t area_fade(uint32_t colour, uint32_t back, int up, int h) {
  if (h <= 1) return colour;
  if (up < 0) up = 0;
  if (up > h - 1) up = h - 1;
  return mix256(colour, back, GRAD_BASE_256 + (256 - GRAD_BASE_256) * up / (h - 1));
}

// The glow over a band's top edge (the web's drop-shadow on its charts, area_render.h): in each
// column, how high a halo `r` px round the edge reaches, as the highest point of the discs of radius
// `r` centred on the edge (`top`, the edge's row in each column) in the columns within reach. A float, so the halo's edge is soft (area_halo_cover). AREA_HALO_NONE where
// the column has no edge.
static constexpr float AREA_HALO_NONE = 1e9f;
inline std::vector<float> area_halo_reach(const std::vector<int32_t> &top, float r) {
  const int32_t n = (int32_t)top.size(), k = (int32_t)r;
  std::vector<float> lift((size_t)k + 1);
  for (int32_t d = 0; d <= k; d++) lift[(size_t)d] = std::sqrt(std::fmax(0.0f, r * r - (float)(d * d)));
  std::vector<float> out(top.size(), AREA_HALO_NONE);
  for (int32_t x = 0; x < n; x++) {
    if (top[(size_t)x] == AREA_NONE) continue;
    float best = AREA_HALO_NONE;
    for (int32_t d = -k; d <= k; d++) {
      const int32_t i = x + d;
      if (i < 0 || i >= n || top[(size_t)i] == AREA_NONE) continue;
      best = std::fmin(best, (float)top[(size_t)i] - lift[(size_t)(d < 0 ? -d : d)]);
    }
    out[(size_t)x] = best;
  }
  return out;
}

// How much of row `y` (its pixel, y to y + 1) a halo reaching up to `reach` covers, in 256ths.
inline int area_halo_cover(float reach, int32_t y) {
  const float c = (float)(y + 1) - reach;
  return c <= 0.0f ? 0 : c >= 1.0f ? 256 : (int)(c * 256.0f + 0.5f);
}

// What a chart's picture is drawn from (area_chart.h area_paint): its size, each band's levels and
// colour, its fill, background, glow and dashed line, hashed (FNV-1a). A paint whose key matches
// the picture's takes no new picture.
inline uint64_t area_paint_key(int32_t w, int32_t h, const std::vector<std::vector<int32_t>> &levels,
                               const std::vector<uint32_t> &colours, bool fade, uint32_t back, uint32_t glow,
                               const std::vector<int32_t> *dash, uint32_t dash_colour) {
  uint64_t k = 1469598103934665603ull;
  auto mix = [&](uint64_t v) {
    for (int i = 0; i < 8; i++) {
      k ^= (v >> (8 * i)) & 0xff;
      k *= 1099511628211ull;
    }
  };
  mix((uint32_t)w);
  mix((uint32_t)h);
  mix(levels.size());
  for (const std::vector<int32_t> &l : levels) {
    mix(l.size());
    for (int32_t v : l) mix((uint32_t)v);
  }
  mix(colours.size());
  for (uint32_t c : colours) mix(c);
  mix(fade ? 1 : 0);
  mix(back);
  mix(glow);
  mix(dash == nullptr ? 0 : 1 + dash->size());
  if (dash != nullptr) {
    for (int32_t v : *dash) mix((uint32_t)v);
  }
  mix(dash_colour);
  return k;
}

}  // namespace luxtokens_ui
