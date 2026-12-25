// TODAY BY (page_breakdown.yaml): GET /api/v1/usage/breakdown?by= as a donut of the day's spend
// (the four largest a slice each, the rest one "other" slice) beside the ranked list of every row
// with its spend and share (dashboard_view_service _shares), one dimension at a time, and the
// detail a tap on a row opens. Plain C++ with no LVGL, checked by tests/test_breakdown_view.cpp.
#pragma once

#include <algorithm>
#include <cmath>
#include <string>
#include <vector>

#include "usage_format.h"

namespace luxtokens_ui {

// The dimensions, in the web page's toggle order (docs/API.md `by`).
static const char *const BREAKDOWN_DIMS[7] = {"repo", "host", "model", "skill", "mcp", "effort", "user"};

// The most rows kept from one answer (their shares are of every row kept), and the bars the page
// has room for; past that the last line says how many more.
static const size_t BREAKDOWN_KEEP = 100;
static const size_t BREAKDOWN_BARS = 16;

struct BreakdownRow {
  std::string label;
  double usd = NAN;
  size_t merged = 0;  // how many values the row sums; 0 for a value's own row
};

struct BreakdownRead {
  std::string by = "repo";  // the dimension shown, as the page's toggle chose it
  std::vector<BreakdownRow> rows;
  std::string read_at;
  bool stale = false;
  std::string detail_label;  // the bar whose detail is open; empty when none is
  bool loading = false;      // a toggle asked for another split and its read has not answered
};

inline BreakdownRead &breakdown_read() {
  static BreakdownRead r;
  return r;
}

// The `by` the server knows, else "repo" (its default): a toggle never sends anything else.
inline std::string breakdown_dim(const std::string &by) {
  for (const char *d : BREAKDOWN_DIMS) {
    if (by == d) return by;
  }
  return "repo";
}

inline size_t breakdown_index(const std::string &by) {
  for (size_t i = 0; i < 7; i++) {
    if (by == BREAKDOWN_DIMS[i]) return i;
  }
  return 0;
}

// What each dimension last answered, so a split shows at once when the page comes to it.
struct BreakdownKept {
  bool known = false;  // it has answered
  std::vector<BreakdownRow> rows;
  std::string read_at;
  bool stale = false;
};

inline BreakdownKept &breakdown_kept(const std::string &by) {
  static BreakdownKept kept[7];
  return kept[breakdown_index(breakdown_dim(by))];
}

// Split `by` answered: kept, and shown when it is the one on the page.
inline void breakdown_answered(const std::string &by, const BreakdownRead &answer) {
  breakdown_kept(by) = {true, answer.rows, answer.read_at, answer.stale};
  BreakdownRead &read = breakdown_read();
  if (breakdown_dim(read.by) != breakdown_dim(by)) return;
  read.rows = breakdown_kept(by).rows;
  read.read_at = answer.read_at;
  read.stale = answer.stale;
  read.loading = false;
}

// Split `by`'s read failed: its last rows are stale.
inline void breakdown_failed(const std::string &by) {
  breakdown_kept(by).stale = true;
  BreakdownRead &read = breakdown_read();
  if (breakdown_dim(read.by) != breakdown_dim(by)) return;
  read.stale = true;
  read.loading = false;
}

// Show split `by`: the detail closes, and the old split's rows go, so they are never shown under the
// new button; what the new split last answered shows, or, with no answer yet, that it is being read.
inline void breakdown_show(const std::string &by) {
  BreakdownRead &read = breakdown_read();
  read.by = breakdown_dim(by);
  read.detail_label.clear();
  const BreakdownKept &kept = breakdown_kept(read.by);
  read.rows = kept.rows;
  read.read_at = kept.read_at;
  read.stale = kept.stale;
  read.loading = !kept.known;
}

// The page stepping through the dimensions by itself while it shows: from repo when it comes up,
// one step every breakdown_step_ms, in the toggle's order; held by an open detail, a pop-up or the
// pause button (rotation.h steps_held); stopped by a tap on a dimension until the page comes up again.
static const uint32_t BREAKDOWN_STEP_MS = 8000;      // a step when the page has no show time
static const uint32_t BREAKDOWN_STEP_MIN_MS = 3000;  // never quicker

struct BreakdownStepper {
  bool on = false;
  uint32_t since = 0;  // millis() the last step was due, or of the page coming up
};

inline BreakdownStepper &breakdown_stepper() {
  static BreakdownStepper s;
  return s;
}

// A step: the page's show time (seconds; 0 when it has none) split evenly across the dimensions.
inline uint32_t breakdown_step_ms(int show_seconds) {
  if (show_seconds <= 0) return BREAKDOWN_STEP_MS;
  return std::max(BREAKDOWN_STEP_MIN_MS, (uint32_t)show_seconds * 1000u / 7u);
}

// The page comes up: on repo, stepping from `now`.
inline void breakdown_step_start(uint32_t now) {
  breakdown_show("repo");
  breakdown_stepper() = {true, now};
}

// The split after the one shown while the page steps, or "" when it does not (stopped by a tap, or
// `held`, as breakdown_step_due): the one to read ahead (read_ahead.h).
inline std::string breakdown_next(bool held = false) {
  if (held || !breakdown_stepper().on) return "";
  return BREAKDOWN_DIMS[(breakdown_index(breakdown_dim(breakdown_read().by)) + 1) % 7];
}

// Every tick while the page shows: true, with the next split shown (and to be painted),
// when a step is due at `now`. A held page owes no step: the step starts again when it is let go.
inline bool breakdown_step_due(uint32_t now, uint32_t step_ms, bool held) {
  BreakdownStepper &s = breakdown_stepper();
  if (!s.on) return false;
  if (held) {
    s.since = now;
    return false;
  }
  if ((int32_t)(now - (s.since + step_ms)) < 0) return false;
  // From when it was due, not from the tick that saw it (a second apart), or the last split's turn
  // would run past the page's own; from now when the loop was held for more than a step.
  s.since += step_ms;
  if ((int32_t)(now - (s.since + step_ms)) >= 0) s.since = now;
  breakdown_show(breakdown_next());
  return true;
}

// A tap on a dimension's button: that split, and no more stepping until the page comes up again.
inline void breakdown_pick(const std::string &by) {
  breakdown_stepper().on = false;
  breakdown_show(by);
}

// The donut's slices: the DONUT_SLICES largest a slice each, in --m-1 to --m-4 by rank, and every
// row after them one "other" slice in --m-5. By rank whatever the dimension, so two models of one
// family are two colours.
static const size_t DONUT_SLICES = 4;
static const int DONUT_OTHER_COLOUR = 5;

inline int slice_colour(size_t rank) { return rank < DONUT_SLICES ? (int)rank + 1 : DONUT_OTHER_COLOUR; }

struct BarLine {
  std::string label, usd, pct;
  double percent = NAN;  // the row's share, 0-100; NaN when the total is unknown
  int colour = DONUT_OTHER_COLOUR;  // the --m-N of its slice (its swatch)
  bool more = false;     // the closing "+N more" line
};

// The values a row stands for, and those every row does.
inline size_t row_values(const BreakdownRow &r) { return r.merged > 0 ? r.merged : 1; }
inline size_t all_values(const std::vector<BreakdownRow> &rows) {
  size_t n = 0;
  for (const BreakdownRow &r : rows) n += row_values(r);
  return n;
}

struct DonutSlice {
  double fraction = 0;  // of the ring, 0..1
  int colour = DONUT_OTHER_COLOUR;  // --m-N
};

struct DonutView {
  std::vector<DonutSlice> slices;  // clockwise from twelve o'clock; none when the total is unknown or 0
  std::string total;               // the day's spend, in the ring's middle
};

// The donut of `rows` (largest first, as the server sends them): a slice for each of the four
// largest that spent something, and one for all the rest together, the server's merged row
// included; no slices when any amount is unknown (as the shares) or nothing was spent.
inline DonutView donut_view(const std::vector<BreakdownRow> &rows) {
  DonutView v;
  double total = 0;
  bool known = true;
  for (const BreakdownRow &r : rows) {
    if (!std::isfinite(r.usd)) known = false;
    else total += r.usd;
  }
  if (!known || !sane_usd(total)) {
    v.total = UNKNOWN;
    return v;
  }
  v.total = usd(total);
  if (total <= 0) return v;
  double rest = 0;
  for (size_t i = 0; i < rows.size(); i++) {
    const double a = std::max(0.0, rows[i].usd);
    if (i >= DONUT_SLICES || rows[i].merged > 0) {
      rest += a;
      continue;
    }
    if (a <= 0) continue;
    v.slices.push_back({a / total, slice_colour(i)});
  }
  if (rest > 0) v.slices.push_back({rest / total, DONUT_OTHER_COLOUR});
  return v;
}

// The list beside the donut, largest first as the server sends them, at most `max_bars` rows: when
// there are more, or the server sent the rest as one row, the last line says how many values, with
// what they spent together.
inline std::vector<BarLine> bar_lines(const std::vector<BreakdownRow> &rows, size_t max_bars) {
  std::vector<double> amounts;
  for (const BreakdownRow &r : rows) amounts.push_back(r.usd);
  std::vector<double> pcts = shares(amounts);
  std::vector<BarLine> out;
  if (max_bars == 0) return out;
  size_t own = rows.size();  // the values' own rows, before the server's merged one
  while (own > 0 && rows[own - 1].merged > 0) own--;
  bool cut = own < rows.size() || rows.size() > max_bars;
  size_t shown = cut ? std::min(own, max_bars - 1) : rows.size();
  for (size_t i = 0; i < shown; i++) {
    BarLine b;
    b.label = rows[i].label;
    b.usd = usd(rows[i].usd);
    b.percent = pcts[i];
    b.pct = pct0(pcts[i]);
    b.colour = slice_colour(i);
    out.push_back(b);
  }
  if (cut) {
    double rest = 0;
    size_t left = 0;
    bool known = true;
    for (size_t i = shown; i < rows.size(); i++) {
      left += row_values(rows[i]);
      if (!std::isfinite(rows[i].usd)) known = false;
      else rest += rows[i].usd;
    }
    BarLine more;
    more.more = true;
    more.label = "+" + std::to_string(left) + " more";
    more.usd = known ? usd(rest) : UNKNOWN;
    out.push_back(more);
  }
  return out;
}

// The list's type beside the donut, as large as each row's height (`height` over `lines` rows)
// leaves room for: a row of LIST_LARGE_PITCH px or more, a name of 26 px and a spend of 40; of
// LIST_MEDIUM_PITCH or more, 26 px throughout; a row less than that, 20 px.
enum ListSize { LIST_LARGE, LIST_MEDIUM, LIST_SMALL };
static const int LIST_LARGE_PITCH = 72, LIST_MEDIUM_PITCH = 42;

inline ListSize list_size(size_t lines, int height) {
  const int pitch = lines == 0 ? height : height / (int)lines;
  return pitch >= LIST_LARGE_PITCH ? LIST_LARGE : pitch >= LIST_MEDIUM_PITCH ? LIST_MEDIUM : LIST_SMALL;
}

// The donut's side (px) in a body `body_w` × `body_h`: as large as the list beside it leaves room
// for (`list_need` px, its widest row, `gap` between), and never taller than the body. Never under
// DONUT_MIN_SIDE: past that the list's longest names end in "…" instead.
static const int DONUT_MIN_SIDE = 560;

inline int donut_side(int body_w, int body_h, int list_need, int gap) {
  int side = std::min(body_h, body_w - gap - list_need);
  return std::max(std::min(DONUT_MIN_SIDE, body_h), side);
}

inline int find_bar(const std::vector<BreakdownRow> &rows, const std::string &label) {
  for (size_t i = 0; i < rows.size(); i++) {
    if (rows[i].label == label) return (int)i;
  }
  return -1;
}

// The detail of bar `i`: its whole label, spend, share to one place and rank.
inline std::vector<std::pair<std::string, std::string>> bar_detail(const std::vector<BreakdownRow> &rows,
                                                                  const std::string &by, size_t i) {
  std::vector<double> amounts;
  for (const BreakdownRow &r : rows) amounts.push_back(r.usd);
  std::vector<double> pcts = shares(amounts);
  std::string share = std::isfinite(pcts[i]) ? fmt("%.1f", pcts[i]) + "% of today" : std::string(UNKNOWN);
  return {
      {by, rows[i].label},
      {"spend today", usd(rows[i].usd)},
      {"share", share},
      {"rank", std::to_string(i + 1) + " of " + std::to_string(all_values(rows))},
  };
}

}  // namespace luxtokens_ui
