// page_frames.h: each screen's latest first frame and entry window and what its paints hold the loop
// for, sent as telemetry's page_frames. Run with `make unit`.
#include <cstdio>
#include <string>

#include "../common/d1001/page_frames.h"

using namespace luxtokens_ui;

static int failures = 0;
static uint32_t clock_ms = 1000;
static uint32_t clock_now() { return clock_ms; }

static void expect(bool ok, const char *what) {
  if (!ok) {
    std::printf("FAIL %s\n", what);
    failures++;
  }
}

static void expect_eq(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s\n  got  %s\n  want %s\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

int main() {
  PageFrames f;
  expect_eq(f.json(), "[]", "nothing measured");

  f.first(20, "trends", 150);
  expect_eq(f.json(), "[{\"screen\":20,\"page\":\"trends\",\"first_ms\":150}]", "a first frame alone");

  f.entry(20, 2800, 65, 171, 2553, 190);
  expect_eq(f.json(),
            "[{\"screen\":20,\"page\":\"trends\",\"first_ms\":150,\"entry_ms\":2800,\"frames\":65,"
            "\"longest_ms\":171,\"drawing_ms\":2553,\"gap_ms\":190}]",
            "first frame and entry window");

  // The latest replaces the last, one entry per screen; a show with no page id keeps the one known.
  f.first(20, "", 140);
  f.entry(20, 2800, 70, 60, 2000, 70);
  expect(f.pages.size() == 1, "one entry per screen");
  expect(f.pages[0].first_ms == 140 && f.pages[0].frames == 70, "the latest kept");
  expect(f.pages[0].page == "trends", "a show without a page id keeps the known one");

  // A screen shown by a swipe outside the rotation's slot: no page id.
  f.first(13, "", 90);
  expect(f.json().find("{\"screen\":13,\"page\":null,\"first_ms\":90}") != std::string::npos, "no page id is null");

  // The flip clock's latest flip, beside the clock's entry.
  PageFrames c;
  c.first(25, "clock", 120);
  c.flip(25, 360, 12, 18, 150);
  expect_eq(c.json(),
            "[{\"screen\":25,\"page\":\"clock\",\"first_ms\":120,\"flip_ms\":360,\"flip_frames\":12,"
            "\"flip_longest_ms\":18,\"flip_drawing_ms\":150}]",
            "a flip's window");

  // A show's paint is the latest and counts towards the longest; any other paint only towards the
  // longest, since a figure changing under a page is no show of it.
  PageFrames p;
  p.first(19, "trends", 160);
  p.paint(19, 62);
  expect_eq(p.json(),
            "[{\"screen\":19,\"page\":\"trends\",\"first_ms\":160,\"paint_ms\":62,\"paint_longest_ms\":62}]",
            "a show's paint");
  p.held(19, 105);
  p.held(19, 12);
  p.paint(19, 40);
  expect(p.pages[0].paint_ms == 40 && p.pages[0].paint_longest_ms == 105, "the latest show's paint, the longest of all");
  // A paint before the screen's first frame has no entry to go in, and makes none: first_ms is
  // required, and page_settle gives that show's paint after it.
  p.held(12, 80);
  expect(p.pages.size() == 1, "a paint makes no entry");

  // A paint script's hold: from where it is made to the end of the paint, a return on the way out
  // included.
  page_frames().first(18, "hosts", 170);
  [] {
    PaintHold hold(18, clock_now);
    clock_ms += 33;
    if (clock_ms > 0) return;
    clock_ms += 1000;
  }();
  expect(page_frames().pages[0].paint_longest_ms == 33, "a paint script's hold is its paint's time");

  // Every figure at its widest still makes whole JSON.
  PageFrames w;
  const uint32_t MOST = 4294967295u;
  w.first(25, "clock", MOST);
  w.paint(25, MOST);
  w.entry(25, MOST, MOST, MOST, MOST, MOST);
  w.flip(25, MOST, MOST, MOST, MOST);
  expect_eq(w.json(),
            "[{\"screen\":25,\"page\":\"clock\",\"first_ms\":4294967295,\"paint_ms\":4294967295,"
            "\"paint_longest_ms\":4294967295,\"entry_ms\":4294967295,\"frames\":4294967295,"
            "\"longest_ms\":4294967295,\"drawing_ms\":4294967295,\"gap_ms\":4294967295,\"flip_ms\":4294967295,"
            "\"flip_frames\":4294967295,\"flip_longest_ms\":4294967295,\"flip_drawing_ms\":4294967295}]",
            "the widest figures");

  // Bounded: a 17th screen is not recorded.
  PageFrames g;
  for (int s = 0; s < 20; s++) g.first(s, "x", 1);
  expect(g.pages.size() == PAGE_FRAMES_MAX, "at most PAGE_FRAMES_MAX screens");

  if (failures == 0) std::printf("page_frames: all passed\n");
  return failures == 0 ? 0 : 1;
}
