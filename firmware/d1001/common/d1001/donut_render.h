// TODAY BY's donut drawn by our code, in one pass, into one opaque RGB565 picture (ADR-003): the
// ring's track, and over it each slice clockwise from twelve o'clock, a gap of the page's colour
// between slices. Each pixel is worked out once and written once, its edges antialiased by how
// much of the pixel the ring and the slice cover; LVGL only shows the picture (donut_chart.h).
// Pure C++ (no LVGL), so `make unit` runs it (tests/test_donut_render.cpp).
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

namespace luxtokens_ui {

// The ring's width, as a share of its outer radius, and the gap between two slices (px).
static const float DONUT_RING = 0.34f;
static const float DONUT_GAP_PX = 4.0f;

// What a donut is drawn from: each slice's share of the ring (0..1, in order, summing to 1 or
// less) and its colour (0xRRGGBB), the page behind the ring and the ring's track (the part no
// slice covers: all of it when there are no slices).
struct DonutInput {
  std::vector<float> fractions;
  std::vector<uint32_t> colours;
  uint32_t back = 0;
  uint32_t track = 0;
};

inline uint16_t donut_rgb565(uint32_t rgb) {
  return (uint16_t)(((rgb >> 8) & 0xF800) | ((rgb >> 5) & 0x07E0) | ((rgb >> 3) & 0x001F));
}

// `over` laid over `under` at `a` (0..1), per channel.
inline uint32_t donut_mix(uint32_t under, uint32_t over, float a) {
  if (a <= 0.0f) return under;
  if (a >= 1.0f) return over;
  uint32_t out = 0;
  for (int s = 0; s < 24; s += 8) {
    const float u = (float)((under >> s) & 0xFF), o = (float)((over >> s) & 0xFF);
    out |= (uint32_t)std::lround(u + (o - u) * a) << s;
  }
  return out;
}

inline float donut_clamp01(float v) { return v < 0.0f ? 0.0f : v > 1.0f ? 1.0f : v; }

// A pixel's place round the ring, 0..4 clockwise from twelve o'clock, for (dx, dy) from the centre
// (y down): the "diamond angle", which orders directions as their angle does but costs a division
// instead of an atan2. A quarter turn is 1.
inline float donut_turn(float dx, float dy) {
  const float y = dx, x = -dy;  // atan2(dx, -dy) is the clockwise angle from twelve
  if (y >= 0.0f) return x >= 0.0f ? y / (x + y) : 1.0f - x / (-x + y);
  return x < 0.0f ? 2.0f - y / (-x - y) : 3.0f + x / (x - y);
}

// Draws the donut, centred, into `px` (`stride` pixels a row), `w` × `h`.
inline void donut_render(uint16_t *px, int32_t stride, int32_t w, int32_t h, const DonutInput &in) {
  const float cx = (float)w / 2.0f, cy = (float)h / 2.0f;
  const float outer = std::max(0.0f, std::min(cx, cy) - 1.0f);
  const float inner = outer * (1.0f - DONUT_RING);

  // Each slice's edges as unit vectors, clockwise from twelve o'clock (x right, y down): the
  // slice runs from its start edge to its end edge. Slices too thin to show past their gaps
  // draw as the gap.
  const size_t n = std::min(in.fractions.size(), in.colours.size());
  // Each slice's edges: where it starts and stops round the ring (donut_turn's 0..4), and each
  // edge's direction as a unit vector, for a pixel's distance from it.
  std::vector<float> start(n), stop(n), sx(n), sy(n), ex(n), ey(n);
  const float tau = 6.28318530718f;
  float at = 0.0f;
  for (size_t i = 0; i < n; i++) {
    const float f = donut_clamp01(in.fractions[i]);
    const float a0 = at * tau;
    at = std::min(1.0f, at + f);
    const float a1 = at * tau;
    sx[i] = std::sin(a0);
    sy[i] = -std::cos(a0);
    ex[i] = std::sin(a1);
    ey[i] = -std::cos(a1);
    start[i] = i == 0 ? 0.0f : stop[i - 1];
    stop[i] = at >= 1.0f ? 4.0f : donut_turn(ex[i], ey[i]);
  }
  // One slice that is the whole ring has no edges to keep apart.
  const bool whole = n == 1 && stop[0] >= 4.0f;

  const uint16_t back = donut_rgb565(in.back);
  const uint16_t track = donut_rgb565(in.track);
  std::vector<uint16_t> flat(n);
  for (size_t i = 0; i < n; i++) flat[i] = donut_rgb565(in.colours[i]);
  // Inside these the ring covers the whole pixel, outside them none of it: only a pixel between
  // the two needs its distance from the centre.
  const float out_far = (outer + 0.5f) * (outer + 0.5f), out_near = (outer - 0.5f) * (outer - 0.5f);
  const float in_far = std::max(0.0f, inner - 0.5f) * std::max(0.0f, inner - 0.5f);
  const float in_near = (inner + 0.5f) * (inner + 0.5f);
  const float half = DONUT_GAP_PX / 2.0f;
  for (int32_t y = 0; y < h; y++) {
    uint16_t *row = px + (size_t)y * (size_t)stride;
    const float dy = (float)y + 0.5f - cy;
    for (int32_t x = 0; x < w; x++) {
      const float dx = (float)x + 0.5f - cx;
      const float d2 = dx * dx + dy * dy;
      if (d2 >= out_far || d2 <= in_far) {
        row[x] = back;
        continue;
      }
      // How much of the pixel the ring covers: its outer and inner edges, half a pixel each way.
      float ring = 1.0f;
      if (d2 > out_near || d2 < in_near) {
        const float d = std::sqrt(d2);
        ring = donut_clamp01(outer - d + 0.5f) * donut_clamp01(d - inner + 0.5f);
      }
      if (n == 0) {
        row[x] = ring >= 1.0f ? track : donut_rgb565(donut_mix(in.back, in.track, ring));
        continue;
      }
      const float a = donut_turn(dx, dy);
      size_t k = n;
      for (size_t i = 0; i < n; i++) {
        if (a >= start[i] && a < stop[i]) {
          k = i;
          break;
        }
      }
      if (k == n) {
        // Past the last slice: the track.
        row[x] = ring >= 1.0f ? track : donut_rgb565(donut_mix(in.back, in.track, ring));
        continue;
      }
      float cover = 1.0f;
      if (!whole) {
        // Distance from each of the slice's edges, along the ring: half the gap each side is the
        // page's colour, antialiased across a pixel. An edge more than a quarter turn away is the
        // far side of its line, never near.
        const float s = a - start[k] > 1.0f ? 1e9f : std::fabs(dx * sy[k] - dy * sx[k]);
        const float e = stop[k] - a > 1.0f ? 1e9f : std::fabs(dx * ey[k] - dy * ex[k]);
        if (s < half + 0.5f || e < half + 0.5f) {
          cover = donut_clamp01(s - half + 0.5f) * donut_clamp01(e - half + 0.5f);
        }
      }
      if (cover >= 1.0f && ring >= 1.0f) {
        row[x] = flat[k];
        continue;
      }
      // In the gap the page shows through, as it does between slices.
      const uint32_t colour = cover >= 1.0f ? in.colours[k] : donut_mix(in.back, in.colours[k], cover);
      row[x] = donut_rgb565(donut_mix(in.back, colour, ring));
    }
  }
}

// The pixels a sweep touched, inclusive; empty when x2 < x1.
struct DonutBox {
  int32_t x1 = 0, y1 = 0, x2 = -1, y2 = -1;
};

// The donut swept in: the ring's pixels from `a` to `b` of a whole turn (0..1, clockwise from twelve
// o'clock) copied from `done`, the finished donut, into `live`, the one on screen, both drawn by
// donut_render at `w` × `h`. Nothing is drawn again: each step copies only the part it passes.
inline DonutBox donut_sweep(uint16_t *live, const uint16_t *done, int32_t stride, int32_t w, int32_t h, float a,
                            float b) {
  DonutBox box;
  a = donut_clamp01(a);
  b = donut_clamp01(b);
  if (b <= a || w <= 0 || h <= 0) return box;
  const float tau = 6.28318530718f;
  const float cx = (float)w / 2.0f, cy = (float)h / 2.0f;
  const float outer = std::max(0.0f, std::min(cx, cy) - 1.0f);
  const float inner = outer * (1.0f - DONUT_RING);
  const float lo = a <= 0.0f ? 0.0f : donut_turn(std::sin(a * tau), -std::cos(a * tau));
  const float hi = b >= 1.0f ? 5.0f : donut_turn(std::sin(b * tau), -std::cos(b * tau));

  // The part's box: its four corners, and the ring's outermost points it passes.
  float x1 = (float)w, y1 = (float)h, x2 = 0.0f, y2 = 0.0f;
  auto reach = [&](float turn, float r) {
    const float x = cx + r * std::sin(turn * tau), y = cy - r * std::cos(turn * tau);
    x1 = std::min(x1, x);
    y1 = std::min(y1, y);
    x2 = std::max(x2, x);
    y2 = std::max(y2, y);
  };
  for (float t : {a, b}) {
    reach(t, outer);
    reach(t, inner);
  }
  for (float t : {0.25f, 0.5f, 0.75f}) {
    if (t > a && t < b) reach(t, outer);
  }
  box.x1 = std::max((int32_t)0, (int32_t)x1 - 2);
  box.y1 = std::max((int32_t)0, (int32_t)y1 - 2);
  box.x2 = std::min(w - 1, (int32_t)x2 + 2);
  box.y2 = std::min(h - 1, (int32_t)y2 + 2);

  const float far = (outer + 0.5f) * (outer + 0.5f);
  const float near = std::max(0.0f, inner - 0.5f) * std::max(0.0f, inner - 0.5f);
  for (int32_t y = box.y1; y <= box.y2; y++) {
    uint16_t *to = live + (size_t)y * (size_t)stride;
    const uint16_t *from = done + (size_t)y * (size_t)stride;
    const float dy = (float)y + 0.5f - cy;
    for (int32_t x = box.x1; x <= box.x2; x++) {
      const float dx = (float)x + 0.5f - cx;
      const float d2 = dx * dx + dy * dy;
      if (d2 >= far || d2 <= near) continue;
      const float t = donut_turn(dx, dy);
      if (t >= lo && t < hi) to[x] = from[x];
    }
  }
  return box;
}

}  // namespace luxtokens_ui
