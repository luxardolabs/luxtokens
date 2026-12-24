// ACTIVE NOW's context chart (sessions_view.h context_plot) drawn by our code, column by column in
// one pass, into one opaque RGB565 picture (ADR-003), as area_render.h draws the area charts: the
// track, the dashed gridlines at the scale's top and middle, the dashed 85% warning level when the
// scale reaches it, and each agent's line (a main agent's solid, a subagent's thinner, dashed and
// faded as web Today's .agent.sub), antialiased by how much of each pixel it covers. A lone point is
// a short level stroke, so it shows. LVGL only shows the picture. Pure C++ (no LVGL), so `make
// unit` runs it (tests/test_context_render.cpp).
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

#include "area_render.h"
#include "sessions_view.h"

namespace luxtokens_ui {

// Web Today's strokes (input.css .context-chart) at the display's 1.7 scale, in px.
static const float CONTEXT_MAIN_PX = 2.7f, CONTEXT_SUB_PX = 1.7f;
static const float CONTEXT_SUB_ON = 5.0f, CONTEXT_SUB_OFF = 3.5f;   // a subagent's dashes
static const float CONTEXT_GRID_ON = 5.0f, CONTEXT_GRID_OFF = 5.0f; // the gridlines'
static const float CONTEXT_WARN_ON = 3.5f, CONTEXT_WARN_OFF = 7.0f; // the warning level's
static const int CONTEXT_SUB_256 = 205;  // a subagent's line at 80% over what it crosses
static const float CONTEXT_EDGE = 2.0f;  // px kept clear at the top and the foot
static const float CONTEXT_LONE_PX = 3.0f;  // a lone point's stroke, either side of it

struct ContextRenderInput {
  ContextPlot plot;
  uint32_t back = 0, grid = 0, warn = 0;
  uint32_t colours[6] = {0, 0, 0, 0, 0, 0};  // --m-N's 0xRRGGBB, index 0 unused
};

// The y (px, down) of `tokens` on a scale to `top` in a chart `h` px tall.
inline float context_y(double tokens, double top, int32_t h) {
  const double share = top > 0 ? std::min(std::max(tokens / top, 0.0), 1.0) : 0.0;
  return (float)((double)h - CONTEXT_EDGE - share * ((double)h - 2 * CONTEXT_EDGE));
}

inline void context_render(uint16_t *out, int32_t stride, int32_t w, int32_t h, const ContextRenderInput &in) {
  if (out == nullptr || w <= 0 || h <= 0) return;
  const ContextPlot &p = in.plot;
  struct Stroke {
    AreaColumns cols;
    uint32_t colour;
    float half;
    bool dashed;
    float run = 0, last = NAN;
  };
  std::vector<Stroke> strokes;
  for (const ContextLine &l : p.lines) {
    std::vector<float> ys(l.tokens.size(), NAN);
    for (size_t i = 0; i < l.tokens.size(); i++) {
      if (!std::isnan(l.tokens[i])) ys[i] = context_y(l.tokens[i], p.top, h);
    }
    const float half = (l.main ? CONTEXT_MAIN_PX : CONTEXT_SUB_PX) / 2.0f;
    Stroke s{area_columns(ys, w, half), in.colours[l.colour >= 1 && l.colour <= 5 ? l.colour : 5], half, !l.main};
    // A lone point (no neighbour drawn either side): a short level stroke round its x.
    const size_t n = ys.size();
    for (size_t i = 0; i < n; i++) {
      if (std::isnan(ys[i]) || (i > 0 && !std::isnan(ys[i - 1])) || (i + 1 < n && !std::isnan(ys[i + 1]))) continue;
      const float cx = area_point_x(i, n, w);
      const int32_t from = std::max<int32_t>(0, (int32_t)std::floor(cx - CONTEXT_LONE_PX));
      const int32_t to = std::min<int32_t>(w - 1, (int32_t)std::floor(cx + CONTEXT_LONE_PX));
      for (int32_t x = from; x <= to; x++) {
        float &lo = s.cols.lo[(size_t)x], &hi = s.cols.hi[(size_t)x], &mid = s.cols.mid[(size_t)x];
        lo = std::isnan(lo) ? ys[i] : std::min(lo, ys[i]);
        hi = std::isnan(hi) ? ys[i] : std::max(hi, ys[i]);
        if (std::isnan(mid)) mid = ys[i];
      }
    }
    strokes.push_back(s);
  }
  const float grid_top = context_y(p.top, p.top, h), grid_mid = context_y(p.top / 2, p.top, h);
  const float warn_y = p.warn ? context_y(CONTEXT_WARN, p.top, h) : NAN;

  std::vector<uint32_t> col((size_t)h);
  for (int32_t x = 0; x < w; x++) {
    std::fill(col.begin(), col.end(), in.back);
    auto level = [&](float y, uint32_t colour, float on, float off) {
      if (std::isnan(y) || std::fmod((float)x, on + off) >= on) return;
      // One whole row, the one `y` falls in, so a 1 px level stays crisp.
      const float lo = std::floor(y), hi = lo + 1.0f;
      for (int32_t r = std::max<int32_t>(0, (int32_t)std::floor(lo)); r < h && (float)r < hi; r++) {
        const int c = area_span_cover(lo, hi, r);
        if (c > 0) col[(size_t)r] = mix256(colour, col[(size_t)r], c);
      }
    };
    if (!p.lines.empty()) {
      level(grid_top, in.grid, CONTEXT_GRID_ON, CONTEXT_GRID_OFF);
      level(grid_mid, in.grid, CONTEXT_GRID_ON, CONTEXT_GRID_OFF);
      level(warn_y, in.warn, CONTEXT_WARN_ON, CONTEXT_WARN_OFF);
    }
    for (Stroke &s : strokes) {
      const float lo0 = s.cols.lo[(size_t)x];
      if (std::isnan(lo0)) {
        s.last = NAN;
        continue;
      }
      if (s.dashed) {
        // On and off by the length along the line, as area_render's dashed line.
        const float y = s.cols.mid[(size_t)x];
        if (!std::isnan(y)) {
          s.run += std::isnan(s.last) ? 0.0f : std::sqrt(1.0f + (y - s.last) * (y - s.last));
          s.last = y;
        }
        if (std::fmod(s.run, CONTEXT_SUB_ON + CONTEXT_SUB_OFF) >= CONTEXT_SUB_ON) continue;
      }
      const float lo = lo0 - s.half, hi = s.cols.hi[(size_t)x] + s.half;
      for (int32_t r = std::max<int32_t>(0, (int32_t)std::floor(lo)); r < h && (float)r < hi; r++) {
        int c = area_span_cover(lo, hi, r);
        if (s.dashed) c = c * CONTEXT_SUB_256 / 256;
        if (c > 0) col[(size_t)r] = mix256(s.colour, col[(size_t)r], c);
      }
    }
    for (int32_t r = 0; r < h; r++) out[(size_t)r * (size_t)stride + (size_t)x] = rgb565(col[(size_t)r]);
  }
}

}  // namespace luxtokens_ui
