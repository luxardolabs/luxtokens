// The web page's .rows tables on the D1001: a head row and a pool of row strips, each a clickable
// line of labels, made once and refilled on every paint, its columns sized from what the rows
// hold (columns.h, table_fit_rows); and the detail panel a tap on a row opens (web_detail.yaml).
// Shared by ACTIVE NOW, LAST REQUESTS and the pages after them, so every table is drawn the same
// way.
#pragma once

#include <cmath>
#include <string>
#include <vector>

#include "lvgl.h"
#include "band_rows.h"
#include "columns.h"
#include "motion.h"
#include "theme_styles.h"
#include "usage_format.h"

namespace luxtokens_ui {

static const int TABLE_MAX_COLS = 8;
static const int TABLE_MAX_ROWS = 21;
// Row pitch and the head row's height (web rows at 20 px with the web page's row gap, ×1.7).
static const lv_coord_t TABLE_PITCH = 31;
static const lv_coord_t TABLE_HEAD_H = 34;

// A column's x and w are its place before the rows are known (the head row of an empty table); the
// widest left-aligned column is the elastic one table_fit_rows gives the rest of the width to.
struct Column {
  lv_coord_t x, w;
  bool right;  // a figure: right-aligned, as the web page's .num
  bool mono;
  const char *head;
  // Its cells hold recolor runs (coloured()); only for cells built from formatted figures, never
  // server text, which recolor_safe would have to change.
  bool recolor = false;
};

struct Table;
struct TapRef {
  Table *table;
  int row;
};

struct Table {
  int ncols = 0, nrows = 0;
  lv_obj_t *head[TABLE_MAX_COLS] = {};
  lv_obj_t *strip[TABLE_MAX_ROWS] = {};
  lv_obj_t *cell[TABLE_MAX_ROWS][TABLE_MAX_COLS] = {};
  lv_coord_t col_w[TABLE_MAX_COLS] = {};
  bool figure[TABLE_MAX_COLS] = {};  // a mono column of plain figures: compacted when too wide
  TapRef taps[TABLE_MAX_ROWS];
  void (*on_tap)(int row) = nullptr;  // a tap on row `row`; nullptr when rows open nothing
  bool built = false;
  // A bar under each row's text (table_add_bars): its track and up to two coloured runs.
  lv_obj_t *track[TABLE_MAX_ROWS] = {};
  // The bar's coloured part: a clear box in the track holding the runs, clipping them; it grows as a
  // page comes up while the track (the 100% behind it) stands still.
  lv_obj_t *fill[TABLE_MAX_ROWS] = {};
  lv_obj_t *run[TABLE_MAX_ROWS][BAR_SEGS] = {};
  lv_coord_t width = 0;
  // What table_fit_rows measures: each row's cell texts as table_row set them, and the column
  // taking the rest of the width.
  std::string text[TABLE_MAX_ROWS][TABLE_MAX_COLS];
  int elastic = -1;
};

// A label held to one line of its font, so a long text ends in "..." at its width instead of
// wrapping onto the line below.
inline void one_line(lv_obj_t *l) {
  lv_obj_set_height(l, lv_font_get_line_height(lv_obj_get_style_text_font(l, LV_PART_MAIN)));
}

// Set `text` on `l` so it fits `width`: as given when it does, else in compact_figure's form
// ($98,765.43 -> $98.8k), so a figure is never cut mid-number. Plain text (no recolor runs).
inline void label_fit(lv_obj_t *l, const std::string &text, lv_coord_t width) {
  const lv_font_t *f = lv_obj_get_style_text_font(l, LV_PART_MAIN);
  lv_point_t size;
  lv_text_get_size(&size, text.c_str(), f, lv_obj_get_style_text_letter_space(l, LV_PART_MAIN), 0, LV_COORD_MAX,
                   LV_TEXT_FLAG_NONE);
  lv_label_set_text(l, (size.x <= width ? text : compact_figure(text)).c_str());
}

// A paint area's width as its page lays it out (a page body is laid out by flow, DESIGN.md).
inline lv_coord_t laid_out_width(lv_obj_t *o) {
  lv_obj_update_layout(o);
  return lv_obj_get_content_width(o);
}
inline lv_coord_t laid_out_height(lv_obj_t *o) {
  lv_obj_update_layout(o);
  return lv_obj_get_content_height(o);
}

// A legend's keys (in `row`, a flex row) kept between screen x `clear_x` and `right_x`: clear of
// a caption left of a right-aligned row, inside the border right of a left-aligned one. Each key
// is at most `key_max` wide and one line, and the last keys are hidden until the row fits. The
// first key always shows.
inline void legend_fit(lv_obj_t *row, lv_obj_t *const *keys, int n, lv_coord_t key_max, lv_coord_t clear_x,
                       lv_coord_t right_x = 1268) {
  for (int k = 0; k < n; k++) {
    lv_obj_set_style_max_width(keys[k], key_max, LV_PART_MAIN);
    lv_label_set_long_mode(keys[k], LV_LABEL_LONG_DOT);
    one_line(keys[k]);
  }
  for (int k = n - 1; k > 0; k--) {
    lv_obj_update_layout(row);
    lv_area_t at;
    lv_obj_get_coords(row, &at);
    if (at.x1 >= clear_x && at.x2 <= right_x) return;
    lv_obj_set_hidden(keys[k], true);
  }
}

// The columns as laid out in `width`: the width past the last column's right edge goes to the
// widest text (left-aligned) column, and the columns after it move right by as much, so a table
// runs edge to edge whatever width it is given.
inline void table_fit(const Column *cols, int ncols, lv_coord_t width, lv_coord_t *x, lv_coord_t *w) {
  lv_coord_t used = 0;
  int widest = -1;
  for (int c = 0; c < ncols; c++) {
    x[c] = cols[c].x;
    w[c] = cols[c].w;
    if (cols[c].x + cols[c].w > used) used = cols[c].x + cols[c].w;
    if (!cols[c].right && (widest < 0 || cols[c].w > cols[widest].w)) widest = c;
  }
  lv_coord_t extra = width - used;
  if (extra <= 0 || widest < 0) return;
  w[widest] += extra;
  for (int c = 0; c < ncols; c++) {
    if (cols[c].x > cols[widest].x) x[c] += extra;
  }
}

inline void table_build(Table &t, lv_obj_t *parent, const Column *cols, int ncols, int nrows,
                        lv_coord_t width, const lv_font_t *head_font, const lv_font_t *text_font,
                        const lv_font_t *mono_font, void (*on_tap)(int)) {
  if (t.built) return;
  t.built = true;
  t.ncols = ncols < TABLE_MAX_COLS ? ncols : TABLE_MAX_COLS;
  lv_coord_t cx[TABLE_MAX_COLS], cw[TABLE_MAX_COLS];
  table_fit(cols, t.ncols, width, cx, cw);
  for (int c = 0; c < t.ncols; c++) {
    t.col_w[c] = cw[c];
    t.figure[c] = cols[c].mono && cols[c].right && !cols[c].recolor;
  }
  for (int c = 0; c < t.ncols; c++) {
    if (!cols[c].right && (t.elastic < 0 || cols[c].w > cols[t.elastic].w)) t.elastic = c;
  }
  t.nrows = nrows < TABLE_MAX_ROWS ? nrows : TABLE_MAX_ROWS;
  t.on_tap = on_tap;
  t.width = width;
  for (int c = 0; c < t.ncols; c++) {
    lv_obj_t *h = lv_label_create(parent);
    lv_obj_set_style_text_font(h, head_font, 0);
    lv_obj_set_style_text_letter_space(h, 1, 0);
    lv_label_set_text(h, cols[c].head);
    lv_label_set_long_mode(h, LV_LABEL_LONG_CLIP);
    one_line(h);
    lv_obj_set_width(h, cw[c]);
    lv_obj_set_style_text_align(h, cols[c].right ? LV_TEXT_ALIGN_RIGHT : LV_TEXT_ALIGN_LEFT, 0);
    lv_obj_set_pos(h, cx[c], 4);
    t.head[c] = h;
  }
  for (int r = 0; r < t.nrows; r++) {
    lv_obj_t *strip = lv_obj_create(parent);
    lv_obj_remove_style_all(strip);
    lv_obj_set_size(strip, width, TABLE_PITCH);
    lv_obj_set_pos(strip, 0, TABLE_HEAD_H + r * TABLE_PITCH);
    lv_obj_set_scrollable(strip, false);
    if (on_tap != nullptr) {
      lv_obj_set_clickable(strip, true);
      t.taps[r] = {&t, r};
      lv_obj_add_event_cb(
          strip,
          [](lv_event_t *e) {
            TapRef *ref = (TapRef *)lv_event_get_user_data(e);
            if (ref->table->on_tap) ref->table->on_tap(ref->row);
          },
          LV_EVENT_CLICKED, &t.taps[r]);
    }
    t.strip[r] = strip;
    for (int c = 0; c < t.ncols; c++) {
      lv_obj_t *l = lv_label_create(strip);
      lv_obj_set_style_text_font(l, cols[c].mono ? mono_font : text_font, 0);
      lv_label_set_long_mode(l, LV_LABEL_LONG_DOT);
      one_line(l);
      lv_obj_set_width(l, cw[c]);
      lv_obj_set_style_text_align(l, cols[c].right ? LV_TEXT_ALIGN_RIGHT : LV_TEXT_ALIGN_LEFT, 0);
      lv_obj_set_pos(l, cx[c], 4);
      lv_obj_set_clickable(l, false);
      if (cols[c].recolor) lv_label_set_recolor(l, true);
      t.cell[r][c] = l;
    }
  }
}

inline void table_heads(Table &t, bool visible, uint32_t colour) {
  for (int c = 0; c < t.ncols; c++) {
    lv_obj_set_style_text_color(t.head[c], lv_color_hex(colour), 0);
    lv_obj_set_hidden(t.head[c], !visible);
  }
}

// Fill row `r` with `cells` in `colours` (one each per column), or hide it when `cells` is null.
inline void table_row(Table &t, int r, const std::string *cells, const uint32_t *colours) {
  if (r < 0 || r >= t.nrows) return;
  if (cells == nullptr) {
    lv_obj_set_hidden(t.strip[r], true);
    return;
  }
  lv_obj_set_hidden(t.strip[r], false);
  for (int c = 0; c < t.ncols; c++) {
    t.text[r][c] = cells[c];
    if (t.figure[c]) label_fit(t.cell[r][c], cells[c], t.col_w[c]);
    else lv_label_set_text(t.cell[r][c], cells[c].c_str());
    lv_obj_set_style_text_color(t.cell[r][c], lv_color_hex(colours[c]), 0);
  }
}

// The width `text` draws at in label `l`'s font, without its recolor markup.
inline lv_coord_t text_width(lv_obj_t *l, const std::string &text) {
  lv_point_t size;
  std::string plain = recolor_plain(text);
  lv_text_get_size(&size, plain.c_str(), lv_obj_get_style_text_font(l, LV_PART_MAIN),
                   lv_obj_get_style_text_letter_space(l, LV_PART_MAIN), 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
  return size.x + 2;
}

// Size the columns to the first `n` rows (filled by table_row) and the heads: each column as wide
// as its widest text, the elastic column the rest (columns.h fit_columns); a figure that no
// longer fits its column compacts (label_fit). Call it after the rows are filled.
inline void table_fit_rows(Table &t, int n) {
  int rows = n < t.nrows ? n : t.nrows;
  int content[TABLE_MAX_COLS], x[TABLE_MAX_COLS], w[TABLE_MAX_COLS];
  for (int c = 0; c < t.ncols; c++) {
    content[c] = text_width(t.head[c], lv_label_get_text(t.head[c]));
    for (int r = 0; r < rows; r++) {
      lv_coord_t cw = text_width(t.cell[r][c], t.text[r][c]);
      if (cw > content[c]) content[c] = cw;
    }
  }
  fit_columns(content, t.ncols, t.elastic, t.width, COLUMN_GAP, COLUMN_MIN_ELASTIC, x, w);
  for (int c = 0; c < t.ncols; c++) {
    t.col_w[c] = w[c];
    lv_obj_set_x(t.head[c], x[c]);
    lv_obj_set_width(t.head[c], w[c]);
    for (int r = 0; r < t.nrows; r++) {
      lv_obj_set_x(t.cell[r][c], x[c]);
      lv_obj_set_width(t.cell[r][c], w[c]);
      if (r < rows && t.figure[c]) label_fit(t.cell[r][c], t.text[r][c], w[c]);
    }
  }
}

// Give each row a bar under its text line, hidden until table_bands makes room for it.
inline void table_add_bars(Table &t) {
  for (int r = 0; r < t.nrows; r++) {
    if (t.track[r] != nullptr) continue;
    auto flat = [](lv_obj_t *parent) {
      lv_obj_t *o = lv_obj_create(parent);
      lv_obj_remove_style_all(o);
      lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
      lv_obj_set_scrollable(o, false);
      lv_obj_set_clickable(o, false);
      lv_obj_set_hidden(o, true);
      return o;
    };
    t.track[r] = flat(t.strip[r]);
    lv_obj_set_pos(t.track[r], 0, TABLE_PITCH);
    lv_obj_set_width(t.track[r], t.width);
    t.fill[r] = flat(t.track[r]);
    lv_obj_set_style_bg_opa(t.fill[r], LV_OPA_TRANSP, 0);
    lv_obj_set_pos(t.fill[r], 0, 0);
    lv_obj_set_width(t.fill[r], t.width);
    lv_obj_set_hidden(t.fill[r], false);
    for (int i = 0; i < BAR_SEGS; i++) {
      t.run[r][i] = flat(t.fill[r]);
      if (glow_style() != nullptr) lv_obj_add_style(t.run[r][i], glow_style(), 0);
    }
  }
}

// Lay the first n rows out as bands filling `height` (head row included), as band_rows.h's
// bands(): few rows stretch, each one's bar taking the band past its text line.
inline int table_bands(Table &t, int n, lv_coord_t height, lv_coord_t gap) {
  int rows = n < t.nrows ? n : t.nrows;
  Bands b = bands(height - TABLE_HEAD_H, rows, TABLE_PITCH, gap);
  for (int r = 0; r < t.nrows; r++) {
    lv_obj_set_pos(t.strip[r], 0, TABLE_HEAD_H + r * b.pitch);
    lv_obj_set_height(t.strip[r], b.pitch);
    if (t.track[r] == nullptr) continue;
    lv_obj_set_height(t.track[r], b.bar);
    lv_obj_set_height(t.fill[r], b.bar);
    for (int i = 0; i < BAR_SEGS; i++) lv_obj_set_height(t.run[r][i], b.bar);
    lv_obj_set_hidden(t.track[r], !(b.bar > 0 && r < rows));
  }
  return b.bar;
}

// Paint row r's bar: its track, and each run in its colour (`colours` by BarColour).
inline void table_bar(Table &t, int r, const Bar &bar, uint32_t track, const uint32_t colours[5]) {
  if (r < 0 || r >= t.nrows || t.track[r] == nullptr) return;
  lv_obj_set_style_bg_color(t.track[r], lv_color_hex(track), 0);
  lv_obj_set_width(t.track[r], t.width);       // the 100% behind the bar, still from the first frame
  grow_width(t.fill[r], t.width, (uint32_t)r);  // the runs clipped to it: only the data grows in
  for (int i = 0; i < BAR_SEGS; i++) {
    lv_obj_t *o = t.run[r][i];
    if (i >= bar.n) {
      lv_obj_set_hidden(o, true);
      continue;
    }
    lv_coord_t x0 = (lv_coord_t)std::lround(bar.seg[i].from * t.width);
    lv_coord_t x1 = (lv_coord_t)std::lround(bar.seg[i].to * t.width);
    if (x1 <= x0) {
      lv_obj_set_hidden(o, true);
      continue;
    }
    lv_obj_set_pos(o, x0, 0);
    lv_obj_set_width(o, x1 - x0);
    lv_obj_set_style_bg_color(o, lv_color_hex(colours[bar.seg[i].colour]), 0);
    lv_obj_set_hidden(o, false);
  }
}

// The detail panel (web_detail.yaml): its title, label/value lines, and an optional list below a
// rule (a session's subagents) in four columns.
struct DetailPanel {
  lv_obj_t *panel, *title, *close, *keys, *values, *rule, *list_h, *list[4];
};

struct DetailColours {
  uint32_t panel, line, text, dim;
};

inline void detail_colours(const DetailPanel &d, const DetailColours &c) {
  lv_obj_set_style_bg_color(d.panel, lv_color_hex(c.panel), 0);
  lv_obj_set_style_border_color(d.panel, lv_color_hex(c.line), 0);
  lv_obj_set_style_bg_color(d.rule, lv_color_hex(c.line), 0);
  for (lv_obj_t *o : {d.title, d.close, d.keys, d.list_h, d.list[3]}) {
    lv_obj_set_style_text_color(o, lv_color_hex(c.dim), 0);
  }
  for (lv_obj_t *o : {d.values, d.list[0], d.list[1], d.list[2]}) {
    lv_obj_set_style_text_color(o, lv_color_hex(c.text), 0);
  }
}

inline void detail_hide(const DetailPanel &d) { lv_obj_set_hidden(d.panel, true); }

// Show the panel: `title`, then one line per (label, value). `list` (four columns, lines joined by
// "\n", each may hold recolor runs) shows under `list_title` below the rule; with no list_title the
// rule and list are hidden. Values are server text in a one-colour label, each on its one line
// (plain_line), cut to `value_chars`.
inline void detail_show(const DetailPanel &d, const std::string &title,
                        const std::vector<std::pair<std::string, std::string>> &lines,
                        const char *list_title, const std::string list[4], size_t value_chars = 52) {
  lv_label_set_text(d.title, title.c_str());
  one_line(d.title);
  std::string keys, values;
  for (const auto &l : lines) {
    if (!keys.empty()) {
      keys += "\n";
      values += "\n";
    }
    keys += l.first;
    values += clip(plain_line(l.second), value_chars);
  }
  lv_label_set_text(d.keys, keys.c_str());
  lv_label_set_text(d.values, values.c_str());
  bool has_list = list_title != nullptr;
  for (lv_obj_t *o : {d.rule, d.list_h, d.list[0], d.list[1], d.list[2], d.list[3]}) {
    lv_obj_set_hidden(o, !has_list);
  }
  if (has_list) {
    lv_label_set_text(d.list_h, list_title);
    for (int i = 0; i < 4; i++) lv_label_set_text(d.list[i], list[i].c_str());
    // The name columns (Inter) take the figure columns' (mono) line pitch, so each line's
    // columns stay level.
    const lv_font_t *figures = lv_obj_get_style_text_font(d.list[2], LV_PART_MAIN);
    lv_coord_t pitch = lv_font_get_line_height(figures) + lv_obj_get_style_text_line_space(d.list[2], LV_PART_MAIN);
    for (int i = 0; i < 2; i++) {
      const lv_font_t *names = lv_obj_get_style_text_font(d.list[i], LV_PART_MAIN);
      lv_obj_set_style_text_line_space(d.list[i], pitch - lv_font_get_line_height(names), 0);
    }
  }
  // With a list the panel takes its full height (web_detail.yaml); without one it ends under its
  // last line (font_label's lines are 40 px apart, from y 72).
  lv_obj_set_height(d.panel, has_list ? 660 : (lv_coord_t)(72 + 40 * lines.size() + 32));
  lv_obj_set_hidden(d.panel, false);
  lv_obj_move_foreground(d.panel);
}

}  // namespace luxtokens_ui
