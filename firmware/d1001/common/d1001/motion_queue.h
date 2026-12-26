// A page's entry animations (motion.h), held until the page is ready to move. LVGL counts an
// animation's time from its start, and showing a page holds the loop after its paint starts them:
// the rest of the paint, then the page's read (rotation_show). Started then, they are over before
// the first frame is drawn. So each waits here, held at its start value, and rotation_show starts
// them all once the read is in. A paint while they wait (the read's) moves a waiting animation's
// end to its new value instead of jumping it there. Checked by tests/test_motion_queue.cpp.
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <numeric>
#include <vector>

namespace luxtokens_ui {

// One animation: `exec` sets property values on `o`, from `from` to `to` over `ms`, after `delay`.
struct Motion {
  void *o;
  void (*exec)(void *, int32_t);
  int32_t from, to;
  uint32_t ms, delay;
};

struct MotionQueue {
  std::vector<Motion> items;

  Motion *find(void *o, void (*exec)(void *, int32_t)) {
    for (Motion &m : items) {
      if (m.o == o && m.exec == exec) return &m;
    }
    return nullptr;
  }
  bool waiting(void *o, void (*exec)(void *, int32_t)) { return find(o, exec) != nullptr; }

  // Holds `m` at its start until the flush; one animation per object and property.
  void queue(const Motion &m) {
    m.exec(m.o, m.from);
    if (Motion *had = find(m.o, m.exec)) {
      *had = m;
    } else {
      items.push_back(m);
    }
  }
  // A waiting animation's end moved to `to`, and its object put back at its start: the paint that
  // moved it may have drawn it at its end meanwhile (a chart's picture taken again shows all of it),
  // and the page's first frame must show it where the animation starts, or it plays twice. False
  // when none waits for that object and property.
  bool retarget(void *o, void (*exec)(void *, int32_t), int32_t to) {
    Motion *m = find(o, exec);
    if (m == nullptr) return false;
    m->to = to;
    m->exec(m->o, m->from);
    return true;
  }
  // How long the waiting animations run once started (ms): the latest end, delay included.
  uint32_t span() const {
    uint32_t end = 0;
    for (const Motion &m : items) {
      if (m.delay + m.ms > end) end = m.delay + m.ms;
    }
    return end;
  }
  // Starts each waiting animation (`start`), and nothing waits after.
  template <typename Start> void flush(Start start) {
    std::vector<Motion> run;
    run.swap(items);
    for (const Motion &m : run) start(m);
  }
  // Puts each waiting animation at its end, unstarted: the page is left before its flush.
  void settle() {
    std::vector<Motion> run;
    run.swap(items);
    for (const Motion &m : run) m.exec(m.o, m.to);
  }
};

// A heatmap's cells in the order luxwx's calendar plays its "Rain High" (and "Rain Low"):
// sorted by value, highest first (lowest first), the i-th of the n valued cells starting
// (i / n) * RAIN_MS in, in RAIN_BATCH_MS batches, so a value band comes up together and the hot
// spots land first. As luxwx spreads only its days with data, a cell with no value (NaN) takes no
// share of the time: it starts at RAIN_MS, after every valued one. Returns each cell's delay (ms),
// in the cells' own order.
static const uint32_t RAIN_MS = 1000, RAIN_BATCH_MS = 50;

inline std::vector<uint32_t> rain_delays(const std::vector<double> &values, bool high_first = true) {
  size_t n = values.size();
  std::vector<size_t> order(n);
  std::iota(order.begin(), order.end(), 0);
  std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) {
    double va = values[a], vb = values[b];
    bool ka = std::isfinite(va), kb = std::isfinite(vb);
    if (ka != kb) return ka;  // valued cells first
    if (!ka) return false;
    return high_first ? va > vb : va < vb;
  });
  size_t valued = (size_t)std::count_if(values.begin(), values.end(), [](double v) { return std::isfinite(v); });
  std::vector<uint32_t> delay(n, RAIN_MS);
  for (size_t rank = 0; rank < valued; rank++) {
    uint32_t at = (uint32_t)((double)rank / (double)valued * RAIN_MS);
    delay[order[rank]] = at / RAIN_BATCH_MS * RAIN_BATCH_MS;
  }
  return delay;
}

// True while the paint for a page coming up runs (rotation_show).
inline bool &entering() {
  static bool on = false;
  return on;
}

// For a paint that draws several pages (paint_trends: TRENDS, WHEN and DAYS): each section calls
// only(its page is the one coming up), so entering() holds for that page's section alone, and it is
// put back as it was when the paint ends. A page is painted again, entering, when it is shown, so
// the other pages' animations would run unseen.
struct EntryScope {
  bool was;
  EntryScope() : was(entering()) {}
  void only(bool shown) { entering() = was && shown; }
  ~EntryScope() { entering() = was; }
  EntryScope(const EntryScope &) = delete;
  EntryScope &operator=(const EntryScope &) = delete;
};

// When rotation_show's paint and read began (millis), for its log line.
struct ShowTiming {
  uint32_t painted = 0;   // the paint started
  uint32_t paint_ms = 0;  // the paint from what was last read
  uint32_t first_ms = 0;  // the first full frame
  uint32_t asked = 0;     // the read asked for
};

// The frames LVGL draws while a page's entry animations run (page_settle opens the window at the
// flush, for their span): how many, how long the longest took, how long drawing took in all (each
// frame from LVGL's refresh start to its refresh end, the flush included), and the longest time
// from one frame drawn to the next. entry_log logs it once the window closes: "screen 19: entry
// 1100 ms, 9 frames (8 fps), longest 180 ms, drawing 1020 ms, longest gap 190 ms". A window with no
// animations stays shut.
struct FrameWindow {
  bool open = false;
  int screen = 0;
  uint32_t from = 0, span = 0;
  uint32_t frames = 0, longest = 0, busy = 0;
  uint32_t gap = 0;  // drawing and waiting both: what the eye sees as a pause
  uint32_t frame_at = 0, drawn_at = 0;
  bool in_frame = false;
  // What the frames redraw: the pixels of the areas LVGL marked, summed over the window, and the
  // frame that redrew the most, with the box around its areas.
  uint64_t redrawn_px = 0;
  uint32_t most_px = 0;
  int32_t most_x = 0, most_y = 0, most_w = 0, most_h = 0;
  uint32_t most_at = 0;  // ms into the window
  // The page was left before the window ran out: it ended there, and counts nothing after.
  bool cut = false;

  void start(int on_screen, uint32_t now, uint32_t span_ms) {
    open = span_ms > 0;
    cut = false;
    screen = on_screen;
    from = now;
    span = span_ms;
    frames = longest = busy = gap = 0;
    in_frame = false;
    redrawn_px = 0;
    most_px = 0;
    most_x = most_y = most_w = most_h = 0;
    most_at = 0;
  }
  // The page left at `now`: an open window still running ends there (its span the time the page
  // was shown), so the next page's paint and first frame are not counted as this page's motion.
  void left(uint32_t now) {
    if (!open || cut || due(now)) return;
    span = now - from;
    cut = true;
    in_frame = false;
  }
  void frame_start(uint32_t now) {
    if (!open || cut) return;
    frame_at = now;
    in_frame = true;
  }
  void frame_end(uint32_t now) {
    if (!open || !in_frame) return;
    in_frame = false;
    uint32_t took = now - frame_at;
    // A gap ends with the window at the latest: an answer held for the motion is painted right after
    // it, before entry_log shuts the window, and that wait is none of the motion's.
    const uint32_t end = due(now) ? from + span : now;
    if (frames > 0 && (int32_t)(end - drawn_at) > (int32_t)gap) gap = end - drawn_at;
    drawn_at = now;
    frames++;
    busy += took;
    if (took > longest) longest = took;
  }
  // The frame about to be drawn, at `now` (the clock, as `from`), redraws `px` pixels, within the
  // box at x, y, w × h.
  void redraws(uint32_t now, uint32_t px, int32_t x, int32_t y, int32_t w, int32_t h) {
    if (!open || cut) return;
    redrawn_px += px;
    if (px > most_px) {
      most_px = px;
      most_x = x, most_y = y, most_w = w, most_h = h;
      most_at = now - from;
    }
  }
  // The pixels a frame redrew, on average over the window's frames.
  uint32_t px_per_frame() const { return frames == 0 ? 0 : (uint32_t)(redrawn_px / frames); }
  // Whether the window has run its span (its frames can be logged).
  bool due(uint32_t now) const { return open && (int32_t)(now - (from + span)) >= 0; }
  // Whether its animations run now: an answer waits for their end (base-d1001.yaml usage_deliver),
  // since parsing and painting it would hold their frames.
  bool running(uint32_t now) const { return open && !cut && !due(now); }
  // Frames a second over the span, rounded.
  uint32_t fps() const { return span == 0 ? 0 : (frames * 1000 + span / 2) / span; }
};

inline FrameWindow &frame_window() {
  static FrameWindow w;
  return w;
}

inline ShowTiming &show_timing() {
  static ShowTiming t;
  return t;
}

inline MotionQueue &motion_queue() {
  static MotionQueue q;
  return q;
}

}  // namespace luxtokens_ui
