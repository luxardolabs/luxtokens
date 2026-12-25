// Reading before showing: which usage reads a page's figures come from, when each last answered, and
// which one to make next while a page stands still, so a swipe or a turn finds the neighbouring
// page's figures already in and shows them at once, its motion started with them, and TODAY BY finds
// its next split the same way. Plain C++ with no LVGL or ESPHome, checked by
// tests/test_read_ahead.cpp; rotation_tick.yaml, rotation_show.yaml and breakdown_go.yaml drive it.
#pragma once

#include <algorithm>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

#include "breakdown_view.h"
#include "rotation.h"

namespace luxtokens_ui {

// A split of TODAY BY as a source: each split is a read of its own.
inline std::string split_source(const std::string &by) { return "breakdown:" + breakdown_dim(by); }

// The reads a page shows (source_fetch.yaml's names). TODAY BY comes up on repo.
inline std::vector<std::string> page_sources(const std::string &page) {
  if (page == "spark" || page == "clock") return {"overview"};
  if (page == "now") return {"overview", "sessions"};
  if (page == "month") return {"month", "overview"};
  if (page == "breakdown") return {split_source("repo")};
  return {page};
}

// When each source last answered, and was last asked (millis).
struct ReadTimes {
  static const uint32_t ASKED_MS = 60000;
  struct Times {
    bool answered = false, asked = false, waiting = false;
    uint32_t answered_at = 0, asked_at = 0;
  };
  std::map<std::string, Times> of;

  void ask(const std::string &source, uint32_t now) {
    of[source].asked = of[source].waiting = true;
    of[source].asked_at = now;
  }
  void answer(const std::string &source, uint32_t now) {
    of[source].answered = true;
    of[source].answered_at = now;
    of[source].waiting = false;
  }
  // A read failed: what the page holds is marked stale, so it is read again when it shows.
  void fail(const std::string &source) { of[source].answered = of[source].waiting = false; }
  // Its answer came for a choice (a range, a span) no longer shown, and was dropped.
  void drop(const std::string &source) { of[source].waiting = false; }
  // Whether a read of it is on its way, so a page that shows meanwhile waits for that one. Past
  // ASKED_MS, longer than a read may take (usage_worker.h USAGE_DEADLINE_MS), it is asked again.
  bool waiting(const std::string &source, uint32_t now) {
    Times &t = of[source];
    return t.waiting && age_ms(t.asked_at, now) < ASKED_MS;
  }

  // How old a source's figures are (ms, rotation.h age_ms); UINT32_MAX when it has none.
  uint32_t age(const std::string &source, uint32_t now) {
    Times &t = of[source];
    return t.answered ? age_ms(t.answered_at, now) : UINT32_MAX;
  }
  // The oldest of a page's sources.
  uint32_t page_age(const std::string &page, uint32_t now) {
    uint32_t oldest = 0;
    for (const std::string &s : page_sources(page)) oldest = std::max(oldest, age(s, now));
    return oldest;
  }
  // Whether to read a source ahead: its figures are `cadence` ms old, and it was not asked within
  // that time (a server that does not answer is not asked every second).
  bool wants(const std::string &source, uint32_t cadence, uint32_t now) {
    Times &t = of[source];
    return age(source, now) >= cadence && (!t.asked || age_ms(t.asked_at, now) >= cadence);
  }
};

inline ReadTimes &read_times() {
  static ReadTimes t;
  return t;
}

// Figures show as they are, with no read on the way in, up to twice their cadence old: a neighbour
// is read again once they are one cadence old, and that read has a cadence to answer in.
inline bool fresh(uint32_t age, uint32_t cadence) { return age / 2 < cadence; }

// A page shown with fresh figures reads again when they are one cadence old, but not within
// SHOWN_READ_MS of coming up, so it does not change as the eye arrives on it: the read_at
// (rotation.h) that gives that.
static const uint32_t SHOWN_READ_MS = 5000;

inline uint32_t read_at_shown(uint32_t now, uint32_t age, uint32_t cadence) {
  return now - std::min(age, cadence > SHOWN_READ_MS ? cadence - SHOWN_READ_MS : 0);
}

// How long a page stands before anything is read ahead: a run of swipes reads nothing on its way.
static const uint32_t AHEAD_AFTER_MS = 1500;

// The source to read now, while the page shown stands still, or "": TODAY BY's next split first
// (`split`, empty when it does not step; its steps `step_ms` apart), then the nearest other page
// after the one shown, then the nearest before it.
inline std::string ahead_source(const Rotation &r, ReadTimes &t, uint32_t now, const std::string &split,
                                uint32_t step_ms) {
  if (!r.started || r.slots.empty() || now - r.shown_at < AHEAD_AFTER_MS) return "";
  if (!split.empty() && t.wants(split_source(split), step_ms, now)) return split_source(split);
  const size_t n = r.slots.size(), at = r.index % n;
  for (bool back : {false, true}) {
    for (size_t i = 1; i < n; i++) {
      const Slot &s = r.slots[(back ? at + n - i : at + i) % n];
      if (s.page == r.slots[at].page) continue;
      for (const std::string &source : page_sources(s.page)) {
        if (t.wants(source, (uint32_t)s.seconds * 1000u, now)) return source;
      }
      break;
    }
  }
  return "";
}

}  // namespace luxtokens_ui
