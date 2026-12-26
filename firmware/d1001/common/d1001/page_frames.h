// What each page costs to draw on this display, for telemetry's page_frames: per screen shown
// since boot, its latest first full frame (page_settle draws the page whole before its animations
// start), its latest entry window (motion_queue.h FrameWindow), and how long its paints hold the
// loop, touch and drawing waiting meanwhile (ADR-003). The PC simulator
// draws many times faster than the P4, so these are the only timings that are the device's; the
// host bench is calibrated against them (make bench-calibrate). Checked by tests/test_page_frames.cpp.
#pragma once

#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

namespace luxtokens_ui {

struct PageFrame {
  int screen = 0;
  std::string page;  // its page id (rotation.h current_page) when the rotation showed it
  uint32_t first_ms = 0;
  bool paint = false;  // a show's paint is known
  uint32_t paint_ms = 0;          // the paint of its latest show
  uint32_t paint_longest_ms = 0;  // the longest any paint held the loop while it was up
  bool entry = false;  // an entry window has closed on it
  uint32_t entry_ms = 0, frames = 0, longest_ms = 0, drawing_ms = 0, gap_ms = 0;
  bool flip = false;  // a flip of the clock's digits has run on it (flip_card.h), its latest:
  uint32_t flip_ms = 0, flip_frames = 0, flip_longest_ms = 0, flip_drawing_ms = 0;
};

// At most one entry per screen; the usage screens are 12..25.
static const size_t PAGE_FRAMES_MAX = 16;

struct PageFrames {
  std::vector<PageFrame> pages;

  PageFrame *find(int screen) {
    for (PageFrame &p : pages) {
      if (p.screen == screen) return &p;
    }
    return nullptr;
  }
  PageFrame *at(int screen) {
    if (PageFrame *had = find(screen)) return had;
    if (pages.size() >= PAGE_FRAMES_MAX) return nullptr;
    pages.push_back(PageFrame{});
    pages.back().screen = screen;
    return &pages.back();
  }
  // The page's first full frame, as it was shown.
  void first(int screen, const std::string &page, uint32_t ms) {
    PageFrame *p = at(screen);
    if (p == nullptr) return;
    if (!page.empty()) p->page = page;
    p->first_ms = ms;
  }
  // Its show's paint, given with that show's first frame.
  void paint(int screen, uint32_t ms) {
    PageFrame *p = find(screen);
    if (p == nullptr) return;
    p->paint = true;
    p->paint_ms = ms;
    held(screen, ms);
  }
  // Any paint while the screen is up (PaintHold): an answer's redraws the charts, where a show's
  // finds them drawn. A screen with no first frame yet has no entry: paint() gives that one.
  void held(int screen, uint32_t ms) {
    PageFrame *p = find(screen);
    if (p != nullptr && ms > p->paint_longest_ms) p->paint_longest_ms = ms;
  }
  // Its entry window, once closed.
  void entry(int screen, uint32_t span, uint32_t frames, uint32_t longest, uint32_t drawing, uint32_t gap) {
    PageFrame *p = at(screen);
    if (p == nullptr) return;
    p->entry = true;
    p->entry_ms = span;
    p->frames = frames;
    p->longest_ms = longest;
    p->drawing_ms = drawing;
    p->gap_ms = gap;
  }
  // Its latest flip window (the flip clock's digits), once closed.
  void flip(int screen, uint32_t span, uint32_t frames, uint32_t longest, uint32_t drawing) {
    PageFrame *p = at(screen);
    if (p == nullptr) return;
    p->flip = true;
    p->flip_ms = span;
    p->flip_frames = frames;
    p->flip_longest_ms = longest;
    p->flip_drawing_ms = drawing;
  }
  // The JSON array telemetry sends (`[]` with nothing measured). Page ids are the firmware's own
  // (lowercase letters), so they need no escaping.
  std::string json() const {
    std::string out = "[";
    char buf[192];
    for (const PageFrame &p : pages) {
      if (out.size() > 1) out += ",";
      std::snprintf(buf, sizeof(buf), "{\"screen\":%d,", p.screen);
      out += buf;
      out += p.page.empty() ? "\"page\":null," : "\"page\":\"" + p.page + "\",";
      std::snprintf(buf, sizeof(buf), "\"first_ms\":%lu", (unsigned long)p.first_ms);
      out += buf;
      if (p.paint) {
        std::snprintf(buf, sizeof(buf), ",\"paint_ms\":%lu,\"paint_longest_ms\":%lu", (unsigned long)p.paint_ms,
                      (unsigned long)p.paint_longest_ms);
        out += buf;
      }
      if (p.entry) {
        std::snprintf(buf, sizeof(buf),
                      ",\"entry_ms\":%lu,\"frames\":%lu,\"longest_ms\":%lu,\"drawing_ms\":%lu,\"gap_ms\":%lu",
                      (unsigned long)p.entry_ms, (unsigned long)p.frames, (unsigned long)p.longest_ms,
                      (unsigned long)p.drawing_ms, (unsigned long)p.gap_ms);
        out += buf;
      }
      if (p.flip) {
        std::snprintf(buf, sizeof(buf),
                      ",\"flip_ms\":%lu,\"flip_frames\":%lu,\"flip_longest_ms\":%lu,\"flip_drawing_ms\":%lu",
                      (unsigned long)p.flip_ms, (unsigned long)p.flip_frames, (unsigned long)p.flip_longest_ms,
                      (unsigned long)p.flip_drawing_ms);
        out += buf;
      }
      out += "}";
    }
    return out + "]";
  }
};

inline PageFrames &page_frames() {
  static PageFrames f;
  return f;
}

// One paint's hold on the loop, from here to the end of the paint script's lambda, whichever way it
// ends: each paint script makes one first (tests/test_paint_hold.py). `clock` is millis.
struct PaintHold {
  int screen;
  uint32_t (*clock)();
  uint32_t from;
  PaintHold(int on_screen, uint32_t (*now)()) : screen(on_screen), clock(now), from(now()) {}
  ~PaintHold() { page_frames().held(screen, clock() - from); }
  PaintHold(const PaintHold &) = delete;
  PaintHold &operator=(const PaintHold &) = delete;
};

}  // namespace luxtokens_ui
