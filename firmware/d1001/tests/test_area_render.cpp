// area_render.h: a stacked area chart drawn column by column into an RGB565 picture. Run with
// `make unit`.
#include <cmath>
#include <cstdio>
#include <vector>

#include "../common/d1001/area_render.h"

using namespace luxtokens_ui;

static int failures = 0;

#define EXPECT(cond, what)            \
  do {                                \
    if (!(cond)) {                    \
      std::printf("FAIL %s\n", what); \
      failures++;                     \
    }                                 \
  } while (0)

static const uint32_t BACK = 0x101010, RED = 0xff0000, BLUE = 0x0000ff, GLOW = 0xe8a54b, DASH = 0x00ff00;

struct Picture565 {
  int32_t w, h;
  std::vector<uint16_t> px;
  Picture565(int32_t w_, int32_t h_) : w(w_), h(h_), px((size_t)(w_ * h_), 0xBEEF) {}
  uint16_t at(int32_t x, int32_t y) const { return px[(size_t)(y * w + x)]; }
};

static std::vector<int32_t> flat(size_t n, int32_t v) { return std::vector<int32_t>(n, v); }

int main() {
  EXPECT(rgb565(0xffffff) == 0xffff && rgb565(0) == 0 && rgb565(0xff0000) == 0xf800 && rgb565(0x00ff00) == 0x07e0 &&
             rgb565(0x0000ff) == 0x001f,
         "rgb565 packs the top bits of each channel");

  // Points: spread edge to edge; levels from the bottom row's middle up to under the pad.
  EXPECT(std::fabs(area_point_x(0, 11, 101) - 0.5f) < 1e-4f && std::fabs(area_point_x(10, 11, 101) - 100.5f) < 1e-4f,
         "the first point on the left column, the last on the right");
  std::vector<float> ys = area_point_ys({0, AREA_SCALE, AREA_NONE}, 42);
  EXPECT(std::fabs(ys[0] - 41.5f) < 1e-4f && std::fabs(ys[1] - (float)AREA_RENDER_PAD) < 1e-4f && std::isnan(ys[2]),
         "0 on the bottom row, the scale under the pad, none for AREA_NONE");

  // One flat band at half height, no glow: the track over it, its colour under it, every pixel written.
  {
    Picture565 p(40, 42);
    AreaInput in;
    in.levels = {flat(5, AREA_SCALE / 2)};
    in.shows = {true};
    in.colours = {RED};
    in.back = BACK;
    area_render(p.px.data(), p.w, p.w, p.h, in);
    bool written = true;
    for (uint16_t v : p.px) written = written && v != 0xBEEF;
    EXPECT(written, "every pixel is written");
    EXPECT(p.at(20, 5) == rgb565(BACK), "over the band: the track");
    EXPECT(p.at(20, 35) == rgb565(RED), "under its line: its fill");
    const float line_y = area_point_ys({AREA_SCALE / 2}, 42)[0];
    EXPECT(p.at(20, (int32_t)line_y) == rgb565(RED), "on its line: its colour");
    EXPECT(p.at(0, 35) == rgb565(RED) && p.at(39, 35) == rgb565(RED), "edge to edge");
  }

  // The glow over the highest band: brighter than the track just over the line, gone well above it.
  {
    Picture565 p(40, 60);
    AreaInput in;
    in.levels = {flat(5, AREA_SCALE / 2)};
    in.shows = {true};
    in.colours = {RED};
    in.back = BACK;
    in.glow = GLOW;
    area_render(p.px.data(), p.w, p.w, p.h, in);
    const int32_t line_y = (int32_t)std::lround(area_point_ys({AREA_SCALE / 2}, 60)[0]);
    EXPECT(p.at(20, line_y - 3) != rgb565(BACK), "a glow just over the line");
    EXPECT(p.at(20, line_y - 3) == rgb565(mix256(GLOW, BACK, AREA_RENDER_NEAR_256)), "the near band's colour");
    EXPECT(p.at(20, line_y - 15) == rgb565(BACK), "none well above it");
    Picture565 q(40, 60);
    in.glow = 0;
    area_render(q.px.data(), q.w, q.w, q.h, in);
    EXPECT(q.at(20, line_y - 3) == rgb565(BACK), "no glow without one");
  }

  // Two stacked bands: each fills from its own line down, the lower over its part.
  {
    Picture565 p(40, 42);
    AreaInput in;
    in.levels = {flat(5, AREA_SCALE / 4), flat(5, 3 * AREA_SCALE / 4)};
    in.shows = {true, true};
    in.colours = {RED, BLUE};
    in.back = BACK;
    area_render(p.px.data(), p.w, p.w, p.h, in);
    EXPECT(p.at(20, 39) == rgb565(RED), "the bottom band at the foot");
    EXPECT(p.at(20, 20) == rgb565(BLUE), "the upper band between the two lines");
    EXPECT(p.at(20, 3) == rgb565(BACK), "the track over both");
    Picture565 q(40, 42);
    in.shows = {true, false};
    area_render(q.px.data(), q.w, q.w, q.h, in);
    EXPECT(q.at(20, 20) == rgb565(BACK), "a band that does not show draws nothing");
  }

  // A band with nothing on its floor stretch draws nothing there: neither fill nor line.
  {
    Picture565 p(100, 42);
    AreaInput in;
    in.levels = {{AREA_SCALE / 2, AREA_SCALE / 2, AREA_NONE, AREA_NONE, AREA_NONE}};
    in.shows = {true};
    in.colours = {RED};
    in.back = BACK;
    area_render(p.px.data(), p.w, p.w, p.h, in);
    EXPECT(p.at(10, 35) == rgb565(RED), "filled where it has points");
    EXPECT(p.at(80, 35) == rgb565(BACK) && p.at(80, 41) == rgb565(BACK), "nothing where it has none");
  }

  // A fading fill: its colour at the top, mixed into the track lower down.
  {
    Picture565 p(20, 100);
    AreaInput in;
    in.levels = {flat(3, AREA_SCALE)};
    in.shows = {true};
    in.colours = {RED};
    in.back = BACK;
    in.fade = true;
    area_render(p.px.data(), p.w, p.w, p.h, in);
    EXPECT(p.at(10, 10) != p.at(10, 95), "darker toward the foot");
    EXPECT(p.at(10, 99) == rgb565(area_fade(RED, BACK, 0, 100)), "the foot as area_fade's bottom");
  }

  // A steep rise: the line has no gap between columns (each column spans the rise through it).
  {
    Picture565 p(10, 102);
    AreaInput in;
    in.levels = {{0, AREA_SCALE}};
    in.shows = {true};
    in.colours = {RED};
    in.back = BACK;
    area_render(p.px.data(), p.w, p.w, p.h, in);
    bool joined = true;
    for (int32_t x = 1; x < 9; x++) {
      const float m = area_columns(area_point_ys(in.levels[0], 102), 10, 1.0f).mid[(size_t)x];
      const int32_t y = (int32_t)std::lround(m);
      joined = joined && p.at(x, y - 1) == rgb565(RED);  // the line reaches above its middle row
    }
    EXPECT(joined, "a steep line is drawn through each column");
  }

  // A peak between two columns' middles is still drawn.
  {
    AreaColumns c = area_columns({50.0f, 10.0f, 50.0f}, 4, 1.0f);
    float least = 1e9f;
    for (float v : c.lo) least = std::fmin(least, v);
    EXPECT(least <= 10.0f + 1e-3f, "the peak's point lies in a column's span");
  }

  // The dashed line over the bands: on, then off, along its length.
  {
    Picture565 p(60, 42);
    AreaInput in;
    in.levels = {flat(3, AREA_SCALE / 4)};
    in.shows = {true};
    in.colours = {RED};
    in.back = BACK;
    in.dash = flat(3, AREA_SCALE / 2);
    in.dash_colour = DASH;
    area_render(p.px.data(), p.w, p.w, p.h, in);
    const int32_t y = (int32_t)area_point_ys({AREA_SCALE / 2}, 42)[0];
    int on = 0, off = 0;
    for (int32_t x = 0; x < 60; x++) (p.at(x, y) == rgb565(DASH) ? on : off)++;
    EXPECT(on > 25 && off > 15, "about six on and four off in every ten px");
    EXPECT(p.at(1, y) == rgb565(DASH) && p.at(7, y) != rgb565(DASH), "it starts on, then breaks");
  }

  // Nothing at all: the track, every pixel.
  {
    Picture565 p(10, 10);
    area_render(p.px.data(), p.w, p.w, p.h, AreaInput{{}, {}, {}, false, BACK, 0, {}, 0});
    bool all = true;
    for (uint16_t v : p.px) all = all && v == rgb565(BACK);
    EXPECT(all, "an empty chart is its track");
    area_render(nullptr, 10, 10, 10, AreaInput{});  // no buffer: nothing happens
  }

  if (failures) {
    std::printf("test_area_render: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("area_render: all passed\n");
  return 0;
}
