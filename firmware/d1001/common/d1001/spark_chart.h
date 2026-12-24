// The OVERVIEW spark: the last 6 h's spend per 5 minutes, stacked by model family, as the web
// page's chart (app/services/views/dashboard_view_service.py, spend_chart): the biggest family at
// the bottom, one shared vertical scale, each family in its --m-N colour. This file is the
// arithmetic, with no LVGL in it, so tests/ can check it; area_chart.h draws it.
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

namespace luxtokens_ui {

// At most this many bands; the smallest families beyond it are merged into one grey "other".
static const int SPARK_MAX_BANDS = 5;
// The most series and buckets kept (6 h of 5 minutes is 72 buckets): series past it are added into
// one "other" as the answer is read (answers.h parse_overview), and more buckets are no answer the
// server sends, refused before any per-bucket memory is taken.
static const size_t SPARK_MAX_MODELS = 16;
static const size_t SPARK_MAX_BUCKETS = 288;

// claude-opus-5-5 -> opus; anything else as given (model_family).
inline std::string model_family(const std::string &model) {
  for (const char *family : {"opus", "sonnet", "haiku", "fable"}) {
    if (model.find(family) != std::string::npos) return family;
  }
  return model;
}

// The --m-N index a family is drawn in: opus 1, sonnet 2, haiku 3, fable 4, anything else 5.
inline int family_colour(const std::string &family) {
  if (family == "opus") return 1;
  if (family == "sonnet") return 2;
  if (family == "haiku") return 3;
  if (family == "fable") return 4;
  return 5;
}

struct SparkBand {
  std::string family;
  std::vector<double> usd;  // one per bucket; NaN: unknown (drawn as 0, the band's total unknown)
  int colour = 5;

  // What a bucket draws: its spend, or 0 when it is unknown, not finite or negative (a refund
  // bucket draws nothing; a band never reaches below the one under it).
  double drawn(size_t i) const {
    return i < usd.size() && std::isfinite(usd[i]) && usd[i] > 0 ? usd[i] : 0.0;
  }
  // The band's spend over the 6 h, or NaN when a bucket is unknown (the legend shows –).
  double total() const {
    double t = 0;
    for (double v : usd) {
      if (std::isnan(v)) return NAN;
      t += v;
    }
    return t;
  }
};

// The server's series (one per model; two models of one family are added together) as the bands
// to draw: by family, the biggest at the bottom, at most SPARK_MAX_BANDS (the rest merged).
inline std::vector<SparkBand> spark_bands(const std::vector<std::string> &models,
                                          const std::vector<std::vector<double>> &usd,
                                          size_t buckets) {
  std::vector<SparkBand> bands;
  if (models.size() > SPARK_MAX_MODELS || usd.size() > SPARK_MAX_MODELS || buckets > SPARK_MAX_BUCKETS) {
    return bands;
  }
  for (size_t m = 0; m < models.size() && m < usd.size(); m++) {
    std::string family = model_family(models[m]);
    auto it = std::find_if(bands.begin(), bands.end(),
                           [&](const SparkBand &b) { return b.family == family; });
    if (it == bands.end()) {
      bands.push_back({family, std::vector<double>(buckets, 0.0), family_colour(family)});
      it = bands.end() - 1;
    }
    for (size_t i = 0; i < buckets; i++) {
      double v = i < usd[m].size() ? usd[m][i] : 0.0;
      if (std::isnan(v) || std::isnan(it->usd[i])) it->usd[i] = NAN;
      else it->usd[i] += v;
    }
  }
  auto weight = [](const SparkBand &b) {
    double t = 0;
    for (size_t i = 0; i < b.usd.size(); i++) t += b.drawn(i);
    return t;
  };
  std::stable_sort(bands.begin(), bands.end(),
                   [&](const SparkBand &a, const SparkBand &b) { return weight(a) > weight(b); });
  if ((int)bands.size() > SPARK_MAX_BANDS) {
    // One the answer itself calls "other" goes into the merged one, never beside it.
    std::stable_partition(bands.begin(), bands.end(), [](const SparkBand &b) { return b.family != "other"; });
    SparkBand other{"other", std::vector<double>(buckets, 0.0), 5};
    for (size_t b = SPARK_MAX_BANDS - 1; b < bands.size(); b++) {
      for (size_t i = 0; i < buckets; i++) {
        double v = bands[b].usd[i];
        other.usd[i] = (std::isnan(v) || std::isnan(other.usd[i])) ? NAN : other.usd[i] + v;
      }
    }
    bands.resize(SPARK_MAX_BANDS - 1);
    bands.push_back(other);
  }
  return bands;
}

// Whether the six hours had no spend: every bucket known and nothing in any. An unknown bucket is
// not "no spend".
inline bool spark_no_spend(const std::vector<SparkBand> &bands) {
  for (const SparkBand &b : bands) {
    double t = b.total();
    if (std::isnan(t) || t > 0) return false;
  }
  return true;
}

// A band's tangent at each bucket for a monotone cubic through its values (Fritsch–Carlson, with
// the Fritsch–Butland harmonic mean): 0 where the values turn (a peak, a trough, a flat), so the
// curve between two buckets stays within their two values: it never dips below 0 nor rises past a
// peak, and the figures stay honest.
inline std::vector<double> monotone_tangents(const std::vector<double> &y) {
  size_t n = y.size();
  std::vector<double> m(n, 0.0);
  if (n < 2) return m;
  m[0] = y[1] - y[0];
  m[n - 1] = y[n - 1] - y[n - 2];
  for (size_t k = 1; k + 1 < n; k++) {
    double d0 = y[k] - y[k - 1], d1 = y[k + 1] - y[k];
    m[k] = d0 * d1 <= 0 ? 0.0 : 2.0 / (1.0 / d0 + 1.0 / d1);
  }
  // The end tangents, held so the first and last pieces stay within their values too.
  if (y[1] == y[0]) m[0] = 0;
  if (y[n - 1] == y[n - 2]) m[n - 1] = 0;
  return m;
}

// The monotone cubic through `y` (tangents `m`) at position `pos` (0 .. n-1, in buckets).
inline double monotone_at(const std::vector<double> &y, const std::vector<double> &m, double pos) {
  size_t n = y.size();
  if (n == 0) return 0;
  if (n == 1 || pos <= 0) return y[0];
  if (pos >= (double)(n - 1)) return y[n - 1];
  size_t k = (size_t)pos;
  double t = pos - (double)k, t2 = t * t, t3 = t2 * t;
  double v = (2 * t3 - 3 * t2 + 1) * y[k] + (t3 - 2 * t2 + t) * m[k] + (-2 * t3 + 3 * t2) * y[k + 1] + (t3 - t2) * m[k + 1];
  double lo = std::min(y[k], y[k + 1]), hi = std::max(y[k], y[k + 1]);
  return v < lo ? lo : v > hi ? hi : v;
}

// Each band's top edge per pixel column, in pixels above the bottom (0..height-2), stacked: a
// band's top is the sum of it and every band below it. The buckets are spread across the width,
// the first at x = 0 and the last at x = width - 1; each band is a smooth curve through its buckets
// (monotone_at), stacked, as the web page's chart. The scale is the highest stacked bucket; with no
// spend everything is 0.
inline std::vector<std::vector<int>> spark_tops(const std::vector<SparkBand> &bands, size_t buckets,
                                               int width, int height) {
  std::vector<std::vector<int>> tops(bands.size(), std::vector<int>(std::max(width, 0), 0));
  if (buckets == 0 || width <= 0 || height <= 2) return tops;
  double peak = 0;
  for (size_t i = 0; i < buckets; i++) {
    double total = 0;
    for (const auto &b : bands) total += b.drawn(i);
    peak = std::max(peak, total);
  }
  if (peak <= 0) return tops;
  const double span = height - 2;
  std::vector<std::vector<double>> ys(bands.size()), ms(bands.size());
  for (size_t b = 0; b < bands.size(); b++) {
    ys[b].resize(buckets);
    for (size_t i = 0; i < buckets; i++) ys[b][i] = bands[b].drawn(i);
    ms[b] = monotone_tangents(ys[b]);
  }
  for (int x = 0; x < width; x++) {
    double pos = (buckets == 1 || width == 1) ? 0.0 : (double)x * (buckets - 1) / (width - 1);
    double floor_v = 0;
    for (size_t b = 0; b < bands.size(); b++) {
      double v = monotone_at(ys[b], ms[b], pos);
      floor_v += v;
      double t = floor_v / peak * span;
      tops[b][x] = t >= span ? (int)span : t > 0 ? (int)std::lround(t) : 0;
    }
  }
  return tops;
}

// ── Colours ─────────────────────────────────────────────────────────────────────────────────

// `a` over `b` by `t` (0: all b, 1: all a), each 0xRRGGBB.
inline uint32_t mix_rgb(uint32_t a, uint32_t b, double t) {
  auto ch = [&](int shift) {
    double x = ((a >> shift) & 0xff) * t + ((b >> shift) & 0xff) * (1 - t);
    int v = (int)(x + 0.5);
    return (uint32_t)(v < 0 ? 0 : v > 255 ? 255 : v) << shift;
  };
  return ch(16) | ch(8) | ch(0);
}

// ── The fill's gradient ───────────────────────────────────────────────────────────────────────

// A stacked chart's fill fades down the chart: full colour at the chart's top row, GRAD_BASE of it at
// the bottom (mixed into the background), the same at every column's height, so a tall column and a
// short one side by side meet without a seam; each band's top edge is a crisp line GRAD_LINE_PX
// wide at full colour over it. The web page's chart draws the same. In 256ths (area_levels.h
// area_fade).
static const int GRAD_BASE_256 = 115;  // 45%
static const int GRAD_LINE_PX = 2;

// `a` over `b` by `f` 256ths, in integers.
inline uint32_t mix256(uint32_t a, uint32_t b, int f) {
  auto ch = [&](int shift) {
    int va = (a >> shift) & 0xff, vb = (b >> shift) & 0xff;
    return (uint32_t)((va * f + vb * (256 - f)) >> 8) << shift;
  };
  return ch(16) | ch(8) | ch(0);
}

// The glow on a chart, as the web's drop-shadow on its charts (input.css: 4 px of the accent at
// 35%): a halo over the chart's top edge, HALO_PX past it (area_render.h). `glow` is the halo's
// colour, 0 for none (a light theme); theme_styles.h apply_theme sets chart_glow().
static const int HALO_PX = 4;

inline uint32_t &chart_glow() {
  static uint32_t colour = 0;
  return colour;
}

}  // namespace luxtokens_ui
