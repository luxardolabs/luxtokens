// A stacked area chart drawn by our code, in one pass, into one opaque RGB565 picture (ADR-003):
// the track behind it, each band's fill (flat, or fading down into the track), the glow over the
// highest band's edge, each band's top as a line, and HOSTS' swap as a dashed line over them all.
// A chart is a function of x, so every part is drawn column by column: a column's pixels are
// worked out once, in internal RAM, and written to the picture once. LVGL only shows the picture
// (area_chart.h); it draws none of it: on the device LVGL's antialiased lines and blended fill
// images cost 17 and 26 ms of a 49 ms HOSTS chart. Pure C++ (no LVGL), so `make unit` runs it
// (tests/test_area_render.cpp).
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

#include "area_levels.h"

namespace luxtokens_ui {

// What a chart is drawn from: each band's levels (bottom band first, each 0..AREA_SCALE, all the
// same length; AREA_NONE where the band draws nothing: area_shown), whether each band shows and
// its colour (0xRRGGBB), the track behind it, the glow (0 for none) and the dashed line's levels
// (empty for none) and colour.
struct AreaInput {
  std::vector<std::vector<int32_t>> levels;
  std::vector<bool> shows;
  std::vector<uint32_t> colours;
  bool fade = false;
  uint32_t back = 0;
  uint32_t glow = 0;
  std::vector<int32_t> dash;
  uint32_t dash_colour = 0;
};

// A band's top line, its glow and HOSTS' dashed swap line, in px (as the web page's).
// The glow is two bands round the line, one HALO_PX past it and one half that, so it fades out.
static const float AREA_RENDER_LINE_PX = (float)GRAD_LINE_PX;
static const float AREA_RENDER_DASH_PX = 2.0f, AREA_RENDER_DASH_ON = 6.0f, AREA_RENDER_DASH_OFF = 4.0f;
static const float AREA_RENDER_NEAR_R = (GRAD_LINE_PX + HALO_PX) / 2.0f, AREA_RENDER_FAR_R = (GRAD_LINE_PX + 2 * HALO_PX) / 2.0f;
static const int AREA_RENDER_NEAR_256 = 61, AREA_RENDER_FAR_256 = 31;  // 24%, 12% of the glow over the track
// Room over a peak's line: the top AREA_RENDER_PAD px take no level.
static const int AREA_RENDER_PAD = 2;

inline uint16_t rgb565(uint32_t rgb) {
  return (uint16_t)(((rgb >> 8) & 0xF800) | ((rgb >> 5) & 0x07E0) | ((rgb >> 3) & 0x001F));
}

// The y (px, down, as a float) of each point of `level` in a chart `h` px tall: AREA_SCALE at the
// top under the pad, 0 on the bottom row's middle. NAN where the level is AREA_NONE.
inline std::vector<float> area_point_ys(const std::vector<int32_t> &level, int32_t h) {
  std::vector<float> ys(level.size(), NAN);
  const float top = (float)AREA_RENDER_PAD, bottom = (float)h - 0.5f;
  for (size_t i = 0; i < level.size(); i++) {
    if (level[i] == AREA_NONE) continue;
    const float f = (float)std::max<int32_t>(0, std::min<int32_t>(AREA_SCALE, level[i])) / (float)AREA_SCALE;
    ys[i] = bottom - f * (bottom - top);
  }
  return ys;
}

// The point i's x (px) of `n` spread over `w` px: the first on the left edge's middle, the last on
// the right's.
inline float area_point_x(size_t i, size_t n, int32_t w) {
  return n < 2 ? 0.5f : 0.5f + (float)i * (float)(w - 1) / (float)(n - 1);
}

// A line through `ys` (area_point_ys) in each column of `w`: the y it passes at the column's
// middle (NAN where the line is absent), and the least and most y it reaches within `reach` px
// either side of the column, its points included, so a peak between two columns is not missed.
struct AreaColumns {
  std::vector<float> mid, lo, hi;
};
inline AreaColumns area_columns(const std::vector<float> &ys, int32_t w, float reach) {
  AreaColumns c;
  c.mid.assign((size_t)std::max<int32_t>(w, 0), NAN);
  c.lo.assign(c.mid.size(), NAN);
  c.hi.assign(c.mid.size(), NAN);
  const size_t n = ys.size();
  if (n < 2 || w <= 0) return c;
  auto widen = [&](size_t x, float y) {
    if (std::isnan(c.lo[x]) || y < c.lo[x]) c.lo[x] = y;
    if (std::isnan(c.hi[x]) || y > c.hi[x]) c.hi[x] = y;
  };
  for (size_t k = 0; k + 1 < n; k++) {
    if (std::isnan(ys[k]) || std::isnan(ys[k + 1])) continue;
    const float ax = area_point_x(k, n, w), bx = area_point_x(k + 1, n, w);
    const float ay = ys[k], by = ys[k + 1];
    const int32_t from = std::max<int32_t>(0, (int32_t)std::floor(ax - reach));
    const int32_t to = std::min<int32_t>(w - 1, (int32_t)std::floor(bx + reach));
    for (int32_t x = from; x <= to; x++) {
      // The segment within [x - reach, x + 1 + reach]: its y at both ends of that stretch.
      const float l = std::max(ax, (float)x - reach), r = std::min(bx, (float)x + 1.0f + reach);
      if (l > r) continue;
      const float t0 = bx > ax ? (l - ax) / (bx - ax) : 0.0f, t1 = bx > ax ? (r - ax) / (bx - ax) : 1.0f;
      widen((size_t)x, ay + (by - ay) * t0);
      widen((size_t)x, ay + (by - ay) * t1);
      const float mx = (float)x + 0.5f;
      if (mx >= ax && mx <= bx) {
        const float t = bx > ax ? (mx - ax) / (bx - ax) : 0.0f;
        const float y = ay + (by - ay) * t;
        if (std::isnan(c.mid[(size_t)x]) || y < c.mid[(size_t)x]) c.mid[(size_t)x] = y;
      }
    }
  }
  return c;
}

// How much of row `r` (r .. r + 1) the span lo .. hi covers, in 256ths.
inline int area_span_cover(float lo, float hi, int32_t r) {
  const float c = std::min((float)r + 1.0f, hi) - std::max((float)r, lo);
  return c <= 0.0f ? 0 : c >= 1.0f ? 256 : (int)(c * 256.0f + 0.5f);
}

// The chart drawn into `out` (RGB565, `stride` pixels a row, `w` × `h`).
inline void area_render(uint16_t *out, int32_t stride, int32_t w, int32_t h, const AreaInput &in) {
  if (out == nullptr || w <= 0 || h <= 0) return;
  const size_t bands = in.levels.size();
  // Each band's line, and the highest band that shows (the glow is over it).
  std::vector<AreaColumns> lines(bands);
  size_t top = bands;
  for (size_t b = 0; b < bands; b++) {
    if (b < in.shows.size() && in.shows[b]) {
      lines[b] = area_columns(area_point_ys(in.levels[b], h), w, AREA_RENDER_LINE_PX / 2.0f);
      top = b;
    }
  }
  // The glow: how high it reaches in each column, from the highest band's line.
  std::vector<float> near, far;
  if (in.glow != 0 && top < bands) {
    std::vector<int32_t> tops((size_t)w, AREA_NONE);
    for (int32_t x = 0; x < w; x++) {
      const float m = lines[top].mid[(size_t)x];
      if (!std::isnan(m)) tops[(size_t)x] = (int32_t)std::lround(m);
    }
    near = area_halo_reach(tops, AREA_RENDER_NEAR_R);
    far = area_halo_reach(tops, AREA_RENDER_FAR_R);
  }
  const uint32_t near_c = mix256(in.glow, in.back, AREA_RENDER_NEAR_256);
  const uint32_t far_c = mix256(in.glow, in.back, AREA_RENDER_FAR_256);
  // Each row's fill colour per band (faded by its height, or flat).
  std::vector<std::vector<uint32_t>> fill(bands);
  for (size_t b = 0; b < bands; b++) {
    if (top == bands || !in.shows[b]) continue;
    fill[b].resize((size_t)h);
    const uint32_t c = b < in.colours.size() ? in.colours[b] : 0;
    for (int32_t r = 0; r < h; r++) fill[b][(size_t)r] = in.fade ? area_fade(c, in.back, h - 1 - r, h) : c;
  }
  const AreaColumns dash = in.dash.size() >= 2 ? area_columns(area_point_ys(in.dash, h), w, AREA_RENDER_DASH_PX / 2.0f)
                                               : AreaColumns{};
  float dash_run = 0.0f;  // how far along the dashed line its pattern has come
  float dash_last = NAN;

  std::vector<uint32_t> col((size_t)h);
  std::vector<int32_t> start(bands);
  for (int32_t x = 0; x < w; x++) {
    std::fill(col.begin(), col.end(), in.back);
    // Where each band's fill starts in this column (h: none here).
    for (size_t b = 0; b < bands; b++) {
      const float m = fill[b].empty() ? NAN : lines[b].mid[(size_t)x];
      start[b] = std::isnan(m) ? h : std::max<int32_t>(0, std::min<int32_t>(h, (int32_t)std::lround(m)));
    }
    // The glow over the highest band's edge, down to where its fill starts: the far band over the
    // track, the near one over that.
    if (!far.empty() && far[(size_t)x] != AREA_HALO_NONE) {
      const int32_t from = std::max<int32_t>(0, (int32_t)std::floor(far[(size_t)x]));
      const int32_t to = top < bands ? start[top] : h;
      for (int32_t r = from; r < to; r++) {
        const uint32_t f = mix256(far_c, in.back, area_halo_cover(far[(size_t)x], r));
        col[(size_t)r] = mix256(near_c, f, area_halo_cover(near[(size_t)x], r));
      }
    }
    // The fills: each band from its line down to where the next band below it starts, so each
    // pixel is written once.
    for (size_t b = 0; b < bands; b++) {
      if (start[b] >= h) continue;
      int32_t end = h;
      for (size_t below = b; below-- > 0;) {
        if (start[below] < h) {
          end = start[below];
          break;
        }
      }
      for (int32_t r = start[b]; r < end; r++) col[(size_t)r] = fill[b][(size_t)r];
    }
    // The lines, the highest band's first, so each lower band's line is over it (as LVGL drew them).
    auto stroke = [&](const AreaColumns &l, uint32_t colour, float half) {
      if (std::isnan(l.lo[(size_t)x])) return;
      const float lo = l.lo[(size_t)x] - half, hi = l.hi[(size_t)x] + half;
      for (int32_t r = std::max<int32_t>(0, (int32_t)std::floor(lo)); r < h && (float)r < hi; r++) {
        const int c = area_span_cover(lo, hi, r);
        if (c > 0) col[(size_t)r] = mix256(colour, col[(size_t)r], c);
      }
    };
    for (size_t b = bands; b-- > 0;) {
      if (!fill[b].empty()) stroke(lines[b], b < in.colours.size() ? in.colours[b] : 0, AREA_RENDER_LINE_PX / 2.0f);
    }
    // The dashed line: on and off by its length along the line.
    if (!dash.mid.empty() && !std::isnan(dash.mid[(size_t)x])) {
      const float y = dash.mid[(size_t)x];
      dash_run += std::isnan(dash_last) ? 0.0f : std::sqrt(1.0f + (y - dash_last) * (y - dash_last));
      dash_last = y;
      if (std::fmod(dash_run, AREA_RENDER_DASH_ON + AREA_RENDER_DASH_OFF) < AREA_RENDER_DASH_ON) {
        stroke(dash, in.dash_colour, AREA_RENDER_DASH_PX / 2.0f);
      }
    } else {
      dash_last = NAN;
    }
    for (int32_t r = 0; r < h; r++) out[(size_t)r * (size_t)stride + (size_t)x] = rgb565(col[(size_t)r]);
  }
}

}  // namespace luxtokens_ui
