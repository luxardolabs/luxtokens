// donut_render.h draws TODAY BY's donut into an RGB565 picture: the ring's track, each slice
// clockwise from twelve o'clock in its colour, the page's colour in the middle, round it and in a
// gap between two slices. Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/donut_render.h"

using namespace luxtokens_ui;

static int failures = 0;

static const int32_t S = 200;  // the picture, square
static const uint32_t BACK = 0x101418, TRACK = 0x222a33, A = 0xe8a54b, B = 0x6fc3ea, C = 0x9be08b;

static std::vector<uint16_t> draw(const DonutInput &in) {
  std::vector<uint16_t> px((size_t)S * S, 0xBEEF);
  donut_render(px.data(), S, S, S, in);
  return px;
}

// The pixel at `deg` clockwise from twelve o'clock, `r` px from the centre.
static uint16_t at(const std::vector<uint16_t> &px, double deg, double r) {
  const double a = deg * 3.14159265358979 / 180.0;
  const int x = (int)std::floor(S / 2.0 + r * std::sin(a));
  const int y = (int)std::floor(S / 2.0 - r * std::cos(a));
  return px[(size_t)y * S + (size_t)x];
}

static void expect(uint16_t got, uint32_t want_rgb, const char *what) {
  const uint16_t want = donut_rgb565(want_rgb);
  if (got != want) {
    std::printf("FAIL %s: got 0x%04x, want 0x%04x\n", what, got, want);
    failures++;
  }
}

int main() {
  // The ring runs from the outer radius (99) in by DONUT_RING of it: its middle is ~82 px out.
  const double mid = (S / 2.0 - 1.0) * (1.0 - DONUT_RING / 2.0);

  // Two slices, a half each, then nothing: every pixel is written, the middle and outside are the
  // page, the slices in order clockwise.
  DonutInput in;
  in.fractions = {0.5f, 0.25f};
  in.colours = {A, B};
  in.back = BACK;
  in.track = TRACK;
  std::vector<uint16_t> px = draw(in);
  size_t untouched = 0;
  for (uint16_t p : px) untouched += p == 0xBEEF;
  if (untouched) {
    std::printf("FAIL every pixel written: %zu left\n", untouched);
    failures++;
  }
  expect(px[(size_t)(S / 2) * S + S / 2], BACK, "the middle is the page");
  expect(px[0], BACK, "outside the ring is the page");
  expect(at(px, 90, mid), A, "first slice at three o'clock");
  expect(at(px, 225, mid), B, "second slice from six to nine");
  expect(at(px, 315, mid), TRACK, "what no slice covers is the track");
  // Between two slices the page shows through, on the line between them.
  expect(at(px, 180, mid), BACK, "a gap between the first and second slices");
  expect(at(px, 0, mid), BACK, "a gap where the first slice starts");

  // One slice that is the whole ring: no gap anywhere, twelve o'clock included.
  in.fractions = {1.0f};
  in.colours = {C};
  px = draw(in);
  expect(at(px, 0, mid), C, "a whole ring has no gap at twelve");
  expect(at(px, 180, mid), C, "a whole ring at six");

  // No slices (the total unknown, or nothing spent): the ring is its track.
  in.fractions.clear();
  in.colours.clear();
  px = draw(in);
  expect(at(px, 45, mid), TRACK, "an empty ring is its track");
  expect(at(px, 200, mid), TRACK, "all round");

  // A slice past a quarter turn keeps its colour on the far side of its edges' lines.
  in.fractions = {0.78f, 0.22f};
  in.colours = {A, B};
  px = draw(in);
  expect(at(px, 140, mid), A, "a big slice across from where it starts");
  expect(at(px, 200, mid), A, "a big slice across its middle");
  expect(at(px, 320, mid), B, "the small slice after it");

  // Antialiased: the ring's edges and the gaps' edges blend the page into the slice, so some
  // pixels are neither.
  size_t blended = 0;
  for (uint16_t p : px) {
    blended += p != donut_rgb565(BACK) && p != donut_rgb565(A) && p != donut_rgb565(B);
  }
  if (blended < 100) {
    std::printf("FAIL the edges blend: %zu blended pixels\n", blended);
    failures++;
  }

  // The sweep: the finished donut laid over its bare track clockwise from twelve o'clock, a part of
  // the turn at a time. What it has passed is the finished donut, what it has not is the track, and
  // it changes nothing outside the box it names.
  {
    DonutInput bare;
    bare.back = BACK;
    bare.track = TRACK;
    in.fractions = {0.4f, 0.35f, 0.25f};
    in.colours = {A, B, C};
    const std::vector<uint16_t> done = draw(in);
    std::vector<uint16_t> live = draw(bare);
    const float stops[] = {0.0f, 0.03f, 0.3f, 0.31f, 0.62f, 1.0f};
    size_t outside = 0;
    for (size_t i = 1; i < sizeof(stops) / sizeof(stops[0]); i++) {
      const std::vector<uint16_t> was = live;
      const DonutBox b = donut_sweep(live.data(), done.data(), S, S, S, stops[i - 1], stops[i]);
      for (int32_t y = 0; y < S; y++) {
        for (int32_t x = 0; x < S; x++) {
          const size_t p = (size_t)y * S + (size_t)x;
          if (live[p] != was[p] && (x < b.x1 || x > b.x2 || y < b.y1 || y > b.y2)) outside++;
        }
      }
      if (stops[i] == 0.3f) {
        expect(at(live, 60, mid), A, "swept: the finished donut");
        expect(at(live, 100, mid), A, "just before the edge");
        expect(at(live, 120, mid), TRACK, "just past the edge: still the track");
        expect(at(live, 330, mid), TRACK, "the far side: still the track");
      }
    }
    if (outside) {
      std::printf("FAIL the sweep changed %zu pixels outside its box\n", outside);
      failures++;
    }
    size_t differ = 0;
    for (size_t p = 0; p < live.size(); p++) differ += live[p] != done[p];
    if (differ) {
      std::printf("FAIL swept all round, %zu pixels are not the finished donut's\n", differ);
      failures++;
    }
  }

  if (failures) {
    std::printf("test_donut_render: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("donut_render: all passed\n");
  return 0;
}
