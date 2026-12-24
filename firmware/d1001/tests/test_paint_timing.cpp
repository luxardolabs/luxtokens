// paint_timing.h: one paint's sections and whole, for the device's log. Run with `make unit`.
#include <cstdio>
#include <string>

#include "../common/d1001/paint_timing.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect_eq(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s\n  got  %s\n  want %s\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

int main() {
  PaintTiming none(1000);
  expect_eq(none.line(19, 1004), "paint 4 ms on screen 19", "no sections: the whole alone");

  PaintTiming p(1000);
  p.mark("top", 1003);
  p.mark("cards", 1015);
  p.mark("chart", 1315);
  expect_eq(p.line(19, 1320), "paint 320 ms on screen 19: top 3 ms, cards 12 ms, chart 300 ms",
            "each section from the end of the one before; the whole to the line");

  PaintTiming wrap(0xFFFFFFF0u);
  wrap.mark("top", 0x10u);
  expect_eq(wrap.line(20, 0x20u), "paint 48 ms on screen 20: top 32 ms", "across millis() wrapping");

  if (failures == 0) std::printf("ok test_paint_timing\n");
  return failures == 0 ? 0 : 1;
}
