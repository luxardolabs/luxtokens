// Where one paint's time goes, for the device's log: a paint script marks the end of each of its
// sections, and the line names each section's milliseconds and the whole. A paint runs on the
// loop, so its whole is the time touch and drawing wait on it (ADR-003: never more than a frame's
// budget). Checked by tests/test_paint_timing.cpp.
#pragma once

#include <cstdint>
#include <cstdio>
#include <string>

namespace luxtokens_ui {

struct PaintTiming {
  uint32_t from = 0, last = 0;
  std::string parts;

  explicit PaintTiming(uint32_t now) : from(now), last(now) {}
  // The section `name` ended at `now`.
  void mark(const char *name, uint32_t now) {
    char buf[48];
    snprintf(buf, sizeof buf, "%s%s %u ms", parts.empty() ? "" : ", ", name, (unsigned)(now - last));
    parts += buf;
    last = now;
  }
  // "paint 455 ms on screen 19: top 3 ms, cards 12 ms, …", the whole from the start to `now`.
  std::string line(int screen, uint32_t now) const {
    char buf[48];
    snprintf(buf, sizeof buf, "paint %u ms on screen %d", (unsigned)(now - from), screen);
    std::string out = buf;
    if (!parts.empty()) out += ": " + parts;
    return out;
  }
};

}  // namespace luxtokens_ui
