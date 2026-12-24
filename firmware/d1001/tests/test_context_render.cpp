// context_render.h: ACTIVE NOW's context chart drawn column by column into an RGB565 picture.
// Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <vector>

#include "../common/d1001/context_render.h"

using namespace luxtokens_ui;

static int failures = 0;

#define EXPECT(cond, what)            \
  do {                                \
    if (!(cond)) {                    \
      std::printf("FAIL %s\n", what); \
      failures++;                     \
    }                                 \
  } while (0)

static const uint32_t BACK = 0x101010, GRID = 0x404040, WARN = 0xe0675a, OPUS = 0xe8a54b, HAIKU = 0x9be08b;

struct Picture565 {
  int32_t w, h;
  std::vector<uint16_t> px;
  Picture565(int32_t w_, int32_t h_) : w(w_), h(h_), px((size_t)(w_ * h_), 0xBEEF) {}
  uint16_t at(int32_t x, int32_t y) const { return px[(size_t)(y * w + x)]; }
  // Whether column x holds `c` (exactly) in any row.
  bool column_has(int32_t x, uint16_t c) const {
    for (int32_t y = 0; y < h; y++) {
      if (at(x, y) == c) return true;
    }
    return false;
  }
};

static ContextLine line(bool main, int colour, std::vector<std::pair<int, double>> at) {
  ContextLine l;
  l.main = main;
  l.colour = colour;
  l.tokens.assign(CONTEXT_MINUTES, NAN);
  for (auto &p : at) l.tokens[(size_t)p.first] = p.second;
  return l;
}

static ContextRenderInput input(std::vector<ContextLine> lines, double top, bool warn) {
  ContextRenderInput in;
  in.plot.lines = lines;
  in.plot.top = top;
  in.plot.warn = warn;
  in.back = BACK;
  in.grid = GRID;
  in.warn = WARN;
  in.colours[1] = OPUS;
  in.colours[3] = HAIKU;
  in.colours[5] = 0x7d8a98;
  return in;
}

int main() {
  const int32_t W = 590, H = 110;  // 60 minutes, 10 px apart
  // The scale: the top under the edge, 0 over the foot.
  EXPECT(std::fabs(context_y(100000, 100000, H) - CONTEXT_EDGE) < 1e-4f, "the top at the edge");
  EXPECT(std::fabs(context_y(0, 100000, H) - (H - CONTEXT_EDGE)) < 1e-4f, "0 at the foot");
  EXPECT(std::fabs(context_y(2e6, 100000, H) - CONTEXT_EDGE) < 1e-4f, "past the top held to it");

  // Nothing to draw: the track alone, every pixel written.
  {
    Picture565 p(W, H);
    context_render(p.px.data(), W, W, H, input({}, 0, false));
    bool all_back = true;
    for (uint16_t v : p.px) all_back = all_back && v == rgb565(BACK);
    EXPECT(all_back, "no line: the track, no gridline");
  }

  // A main agent's line, flat at half the scale from minute 10 to 20: solid in its colour there,
  // nothing before it; the gridlines dashed at the top and the middle; no warning level.
  {
    Picture565 p(W, H);
    std::vector<std::pair<int, double>> pts;
    for (int m = 10; m <= 20; m++) pts.push_back({m, 50000});
    context_render(p.px.data(), W, W, H, input({line(true, 1, pts)}, 100000, false));
    const int32_t mid = (int32_t)std::lround(context_y(50000, 100000, H) - 0.5f);
    bool solid = true;
    for (int32_t x = 105; x <= 200; x++) solid = solid && p.column_has(x, rgb565(OPUS));
    EXPECT(solid, "the main line solid in its model's colour along its run");
    EXPECT(!p.column_has(50, rgb565(OPUS)) && !p.column_has(300, rgb565(OPUS)), "nothing outside its run");
    const int32_t top = (int32_t)std::floor(context_y(100000, 100000, H));
    EXPECT(p.at(0, top) == rgb565(GRID) && p.at(7, top) == rgb565(BACK), "the top gridline dashed, one whole row");
    EXPECT(p.at(0, top - 1) == rgb565(BACK) && p.at(0, top + 1) == rgb565(BACK), "the gridline one row thick");
    EXPECT(p.at(300, mid) != rgb565(BACK) || p.at(302, mid) != rgb565(BACK), "the middle gridline over the track");
    bool warn = false;
    for (int32_t x = 0; x < W; x++) {
      for (int32_t y = 0; y < H; y++) warn = warn || p.at(x, y) == rgb565(WARN);
    }
    EXPECT(!warn, "no warning level below 850k");
  }

  // The warning level at 85% of the scale once it reaches 850k.
  {
    Picture565 p(W, H);
    context_render(p.px.data(), W, W, H, input({line(true, 1, {{59, 900000}})}, 1000000, true));
    const float y = context_y(CONTEXT_WARN, 1000000, H);
    bool seen = false;
    for (int32_t x = 0; x < 40; x++) seen = seen || p.at(x, (int32_t)std::floor(y)) != rgb565(BACK);
    EXPECT(seen, "the warning level drawn");
    // A lone point: a short stroke round minute 59, at the right edge.
    EXPECT(p.column_has(W - 1, rgb565(OPUS)) && p.column_has(W - 3, rgb565(OPUS)), "a lone point shows as a stroke");
    EXPECT(!p.column_has(W - 10, rgb565(OPUS)), "a lone point's stroke is short");
  }

  // A subagent's line: dashed (some columns along its run hold none of it) and faded (never its
  // full colour), and under a main agent's line drawn after it.
  {
    Picture565 p(W, H);
    std::vector<std::pair<int, double>> pts;
    for (int m = 0; m < 60; m++) pts.push_back({m, 30000});
    context_render(p.px.data(), W, W, H, input({line(false, 3, pts)}, 100000, false));
    const int32_t y = (int32_t)std::floor(context_y(30000, 100000, H));
    int on = 0, off = 0;
    for (int32_t x = 0; x < W; x++) (p.at(x, y) != rgb565(BACK) ? on : off)++;
    EXPECT(on > 0 && off > 0, "a subagent's line dashed");
    bool full = false;
    for (int32_t x = 0; x < W; x++) full = full || p.column_has(x, rgb565(HAIKU));
    EXPECT(!full, "a subagent's line faded, never its full colour");

    Picture565 both(W, H);
    context_render(both.px.data(), W, W, H, input({line(false, 3, pts), line(true, 1, pts)}, 100000, false));
    bool over = true;
    for (int32_t x = 10; x < W - 10; x++) over = over && both.at(x, y) == rgb565(OPUS);
    EXPECT(over, "the main line drawn over the subagent's");
  }

  if (failures) {
    std::printf("test_context_render: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("context_render: all passed\n");
  return 0;
}
