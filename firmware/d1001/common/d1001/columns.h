// A table's columns laid out from what they hold: each as wide as its widest text (its head
// included), a gap between, and one elastic column (the table's name or repo column) taking the
// rest of the width, so a long name shows whole when the figures leave it room and the figures sit
// where their text ends. Plain C++ with no LVGL or ESPHome, checked by tests/test_columns.cpp;
// table_widgets.h measures the text and places the labels.
#pragma once

#include <string>

namespace luxtokens_ui {

// The space between two columns, and the narrowest the elastic column gives up to.
static const int COLUMN_GAP = 20;
static const int COLUMN_MIN_ELASTIC = 80;

// x and w for `n` columns whose widest texts are `content`, in `width`. The elastic column takes
// what the others leave; when they leave it less than `min_elastic`, it keeps `min_elastic` and the
// others share what is left in proportion to their content (their figures then compact).
inline void fit_columns(const int *content, int n, int elastic, int width, int gap, int min_elastic, int *x, int *w) {
  if (n <= 0) return;
  int others = 0;
  for (int c = 0; c < n; c++) {
    if (c != elastic) others += content[c];
  }
  int gaps = gap * (n - 1);
  int left = width - gaps - others;
  double scale = 1.0;
  if (elastic < 0 || elastic >= n) {
    if (left < 0 && others > 0) scale = (double)(width - gaps) / others;
  } else if (left < min_elastic) {
    int room = width - gaps - min_elastic;
    scale = others > 0 && room > 0 ? (double)room / others : 0.0;
    left = min_elastic;
  }
  int at = 0;
  for (int c = 0; c < n; c++) {
    w[c] = c == elastic ? left : (int)(content[c] * scale);
    if (w[c] < 0) w[c] = 0;
    x[c] = at;
    at += w[c] + gap;
  }
  // Rounding leaves the last column short of the edge: it ends on it.
  if (n > 0 && at - gap < width) w[n - 1] += width - (at - gap);
}

// `s` without its recolor runs' markup ("#RRGGBB text#" -> "text"), as a label draws it.
inline std::string recolor_plain(const std::string &s) {
  std::string out;
  size_t i = 0;
  while (i < s.size()) {
    if (s[i] == '#') {
      // An opening "#RRGGBB " or a closing "#" (coloured() keeps every other '#' out of its text).
      if (i + 8 <= s.size() && s[i + 7] == ' ') {
        bool hex = true;
        for (size_t k = i + 1; k < i + 7; k++) {
          char c = s[k];
          if (!((c >= '0' && c <= '9') || (c >= 'A' && c <= 'F') || (c >= 'a' && c <= 'f'))) hex = false;
        }
        if (hex) {
          i += 8;
          continue;
        }
      }
      i++;
      continue;
    }
    out += s[i++];
  }
  return out;
}

}  // namespace luxtokens_ui
