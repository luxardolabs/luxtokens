// The usage pages' charts on LVGL's own chart widget (lv_chart, built in with -DLV_USE_CHART=1 in
// the esphome: block): LVGL draws the bars, lines and gridlines through its renderer, antialiased,
// and a page only sets values and colours. Made once per page and refilled on every paint.
#pragma once

#include <cstdint>
#include <vector>

#include "lvgl.h"

namespace luxtokens_ui {

// A chart filling `parent`, of `type`, with no frame, padding or gridlines of its own; `series`
// series made for it, bottom first (a stacked bar's first series is its lowest part).
inline lv_obj_t *chart_make(lv_obj_t *parent, lv_chart_type_t type, size_t series,
                            std::vector<lv_chart_series_t *> &out) {
  lv_obj_t *c = lv_chart_create(parent);
  lv_obj_set_size(c, lv_pct(100), lv_pct(100));
  lv_obj_set_pos(c, 0, 0);
  lv_obj_set_style_bg_opa(c, LV_OPA_TRANSP, LV_PART_MAIN);
  lv_obj_set_style_border_width(c, 0, LV_PART_MAIN);
  lv_obj_set_style_pad_all(c, 0, LV_PART_MAIN);
  lv_obj_set_style_radius(c, 0, LV_PART_MAIN);
  lv_obj_set_style_radius(c, 0, LV_PART_ITEMS);
  lv_obj_set_scrollable(c, false);
  lv_obj_set_clickable(c, false);
  lv_chart_set_type(c, type);
  lv_chart_set_div_line_count(c, 0, 0);
  out.clear();
  for (size_t i = 0; i < series; i++) out.push_back(lv_chart_add_series(c, lv_color_hex(0), LV_CHART_AXIS_PRIMARY_Y));
  return c;
}

// A stacked bar's part as LVGL takes it: a part with nothing to show is no point at all. LVGL's
// stacked chart skips every value at or below 0 with a warning, logged once per part per bar on
// every draw, and that many log lines hold the loop for seconds on the device's serial log.
inline int32_t stacked_part(int32_t value) { return value > 0 ? value : LV_CHART_POINT_NONE; }

// Gridlines across the chart: `count` evenly from its top to its bottom, in `colour`, 1 px.
inline void chart_grid(lv_obj_t *c, uint32_t count, uint32_t colour) {
  lv_chart_set_div_line_count(c, count, 0);
  lv_obj_set_style_line_color(c, lv_color_hex(colour), LV_PART_MAIN);
  lv_obj_set_style_line_width(c, 1, LV_PART_MAIN);
}

// Bars `fill` (0-100) percent of their slot: the gap between bars is the rest, from the chart's
// width and its `points`.
inline void chart_bar_fill(lv_obj_t *c, uint32_t points, int fill) {
  lv_obj_update_layout(c);
  int w = lv_obj_get_content_width(c);
  int gap = points > 0 ? (int)((int64_t)w * (100 - fill) / 100 / (int32_t)points) : 0;
  lv_obj_set_style_pad_column(c, gap, LV_PART_MAIN);
  lv_obj_set_style_pad_column(c, 0, LV_PART_ITEMS);
}

// A heatmap's cells: LVGL objects made once on `parent` (`pool` grows to `n`), each a plain
// rectangle LVGL draws, with corners rounded to `radius`. heat_cell places and colours one.
inline void heat_cells(lv_obj_t *parent, std::vector<lv_obj_t *> &pool, size_t n, int radius) {
  while (pool.size() < n) {
    lv_obj_t *o = lv_obj_create(parent);
    lv_obj_remove_style_all(o);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, LV_PART_MAIN);
    lv_obj_set_style_radius(o, radius, LV_PART_MAIN);
    lv_obj_set_scrollable(o, false);
    lv_obj_set_clickable(o, false);
    pool.push_back(o);
  }
}

// Cell `o` at (x, y), w × h, filled with `fill`; or, `outline` set, an empty cell drawn as a 1 px
// frame in that colour (a day before the data).
inline void heat_cell(lv_obj_t *o, int x, int y, int w, int h, uint32_t fill, uint32_t outline = 0,
                      bool outlined = false) {
  lv_obj_set_pos(o, x, y);
  lv_obj_set_size(o, w, h);
  lv_obj_set_style_bg_opa(o, outlined ? LV_OPA_TRANSP : LV_OPA_COVER, LV_PART_MAIN);
  lv_obj_set_style_bg_color(o, lv_color_hex(fill), LV_PART_MAIN);
  lv_obj_set_style_border_width(o, outlined ? 1 : 0, LV_PART_MAIN);
  lv_obj_set_style_border_color(o, lv_color_hex(outline), LV_PART_MAIN);
  lv_obj_set_hidden(o, false);
}

}  // namespace luxtokens_ui
