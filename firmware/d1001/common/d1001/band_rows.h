// Rows as bands (table_widgets.h table_bands): a table with few rows stretches them to fill its
// height, and each row's bar takes what its text line leaves. Plain C++ with no LVGL, checked by
// tests/test_today_view.cpp.
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>

namespace luxtokens_ui {

// A section's rows as bands that fill its table: n rows share `height` (below the head row)
// evenly, never closer than one text line (`line`); what a band holds past its text line, less
// `gap` above the next band, is its bar, and the last band's bar ends at the table's foot. A bar
// under `min_bar` is not drawn, and rows with no bar keep no gap: they share the height alone, so
// the last row's text ends inside the foot.
struct Bands {
  int pitch = 0, bar = 0;
};

inline Bands bands(int height, int n, int line, int gap, int min_bar = 6) {
  Bands b;
  b.pitch = line;
  if (n <= 0 || height <= 0) return b;
  int even = (height + gap) / n;
  if (even > line) b.pitch = even;
  int bar = b.pitch - line - gap;
  b.bar = bar >= min_bar ? bar : 0;
  if (b.bar == 0) b.pitch = std::max(line, height / n);
  return b;
}

// Rows whose bar sits beside their text (TODAY BY): n rows share `height` evenly, never closer
// than `min_pitch`, and each bar, centred in its row, is as thick as the row less `gap`, never
// under `min_bar`.
inline Bands side_bands(int height, int n, int min_pitch, int gap, int min_bar) {
  Bands b;
  b.pitch = min_pitch;
  if (n > 0 && height > 0 && height / n > min_pitch) b.pitch = height / n;
  b.bar = b.pitch - gap > min_bar ? b.pitch - gap : min_bar;
  return b;
}

// One coloured run of a row's bar, as fractions 0-1 of the bar's width.
enum BarColour { BAR_MODEL, BAR_FADED, BAR_ACCENT, BAR_OK, BAR_WARN };
struct BarSeg {
  double from = 0, to = 0;
  BarColour colour = BAR_FADED;
};
static const int BAR_SEGS = 2;
struct Bar {
  BarSeg seg[BAR_SEGS];
  int n = 0;
};

// `a` faded `frac` (0-1) of the way into `b`, both 0xRRGGBB: a bar's second run, the model's
// colour into the track.
inline uint32_t fade(uint32_t a, uint32_t b, double frac) {
  uint32_t out = 0;
  for (int shift = 0; shift <= 16; shift += 8) {
    double ca = (a >> shift) & 0xff, cb = (b >> shift) & 0xff;
    out |= (uint32_t)std::lround(ca + (cb - ca) * frac) << shift;
  }
  return out;
}

inline double unit(double v) {
  if (!std::isfinite(v) || v < 0) return 0.0;
  return v > 1 ? 1.0 : v;
}

}  // namespace luxtokens_ui
