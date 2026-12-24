// page_frames.h: each screen's latest first frame and entry window, sent as telemetry's
// page_frames. Run with `make unit`.
#include <cstdio>
#include <string>

#include "../common/d1001/page_frames.h"

using namespace luxtokens_ui;

static int failures = 0;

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

  f.entry(20, 2800, 65, 171, 2553);
  expect_eq(f.json(),
            "[{\"screen\":20,\"page\":\"trends\",\"first_ms\":150,\"entry_ms\":2800,\"frames\":65,"
            "\"longest_ms\":171,\"drawing_ms\":2553}]",
            "first frame and entry window");

  // The latest replaces the last, one entry per screen; a show with no page id keeps the one known.
  f.first(20, "", 140);
  f.entry(20, 2800, 70, 60, 2000);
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

  // Bounded: a 17th screen is not recorded.
  PageFrames g;
  for (int s = 0; s < 20; s++) g.first(s, "x", 1);
  expect(g.pages.size() == PAGE_FRAMES_MAX, "at most PAGE_FRAMES_MAX screens");

  if (failures == 0) std::printf("page_frames: all passed\n");
  return failures == 0 ? 0 : 1;
}
