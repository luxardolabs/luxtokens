// The stacked area charts (the HEADER and SPARK spark, HOSTS' CPU and memory charts): each drawn by
// our code into one opaque RGB565 picture (area_render.h: the track, each band's fill flat or
// fading, a dark theme's glow over the highest band's edge, each band's top as a line, and HOSTS'
// swap as a dashed line over the bands), which LVGL shows as an image and uncovers from the left as
// a page comes up (picture.h). LVGL draws none of the chart itself: on the device its antialiased
// lines and blended fill images cost 17 and 26 ms of a 49 ms HOSTS chart, and the one pass here
// writes each pixel once (ADR-003).
#pragma once

#include <cstdint>
#include <vector>

#include "area_levels.h"
#include "area_render.h"
#include "lvgl.h"
#include "motion.h"
#include "picture.h"

namespace luxtokens_ui {

struct AreaChart {
  lv_obj_t *frame = nullptr;  // the page's widget the chart fills
  lv_obj_t *box = nullptr;    // the chart's place in the frame: the picture is shown over it
  size_t bands = 0;
  int32_t width = 0;  // the chart's, as last painted
  // What the picture was drawn from (area_levels.h area_paint_key): a paint with the same key draws
  // nothing.
  uint64_t key = 0;
  Picture picture;
};

// A chart filling `frame` (a plain widget the page lays out), with `bands` bands. Made once per
// widget and kept.
inline AreaChart *area_make(lv_obj_t *frame, size_t bands) {
  AreaChart *a = new AreaChart();
  a->frame = frame;
  a->bands = bands;
  a->box = lv_obj_create(frame);
  lv_obj_remove_style_all(a->box);
  lv_obj_set_pos(a->box, 0, 0);
  lv_obj_set_size(a->box, 0, 0);
  lv_obj_set_scrollable(a->box, false);
  lv_obj_set_clickable(a->box, false);
  return a;
}

// Draw `levels` (each band's, bottom first, all the same length: area_levels.h) in `colours`, at
// the frame's size as the page lays it out, into the chart's picture. `fade`: each fill fades down
// into `back`. `glow`: the glow's colour, 0 for none. `dash`: the dashed line's values (area_line),
// or null. A chart drawn from the same as its picture keeps it.
inline void area_paint(AreaChart *a, const std::vector<std::vector<int32_t>> &levels,
                       const std::vector<uint32_t> &colours, bool fade, uint32_t back, uint32_t glow,
                       const std::vector<int32_t> *dash = nullptr, uint32_t dash_colour = 0) {
  lv_obj_update_layout(a->frame);
  const int32_t w = lv_obj_get_content_width(a->frame), h = lv_obj_get_content_height(a->frame);
  const uint64_t key = area_paint_key(w, h, levels, colours, fade, back, glow, dash, dash_colour);
  if (a->picture.shown && key == a->key) return;
  a->key = key;
  lv_obj_set_size(a->box, w, h);
  a->width = w;

  AreaInput in;
  const size_t n = levels.empty() ? 0 : levels[0].size();
  in.levels.assign(a->bands, std::vector<int32_t>(n, AREA_NONE));
  in.shows.assign(a->bands, false);
  in.colours.assign(a->bands, 0);
  for (size_t b = 0; b < a->bands && b < levels.size(); b++) {
    if (levels[b].size() != n) continue;
    in.shows[b] = area_band_shows(levels[b], b > 0 ? &levels[b - 1] : nullptr);
    in.levels[b] = area_shown(levels[b]);
    if (b < colours.size()) in.colours[b] = colours[b];
  }
  in.fade = fade;
  in.back = back;
  in.glow = glow;
  if (dash != nullptr && dash->size() >= 2) in.dash = *dash;
  in.dash_colour = dash_colour;

  if (w <= 0 || h <= 0 || !picture_buffer(a->picture, w, h, LV_COLOR_FORMAT_RGB565)) {
    picture_hide(a->picture);
    return;
  }
  area_render((uint16_t *)a->picture.pic->data, (int32_t)(a->picture.pic->header.stride / 2), w, h, in);
  picture_show(a->picture, a->box, false);
}

// A point every this many px: the spark's smooth curves need few; HOSTS' charts follow minute
// buckets over hours, so take more.
static const int AREA_SPARK_PX = 6;
static const int AREA_HOST_PX = 4;

// The spark (spark_chart.h's stacked, smooth bands; `colours[n]` is --m-n's 0xRRGGBB, index 0
// unused), its fill fading into `bg`.
inline void paint_spark(AreaChart *a, const std::vector<SparkBand> &bands, size_t buckets,
                        const uint32_t colours[6], uint32_t bg) {
  lv_obj_update_layout(a->frame);
  size_t points = area_points(lv_obj_get_content_width(a->frame), AREA_SPARK_PX);
  std::vector<uint32_t> band_rgb(bands.size());
  for (size_t b = 0; b < bands.size(); b++) band_rgb[b] = colours[bands[b].colour];
  area_paint(a, spark_levels(bands, buckets, points), band_rgb, true, bg, chart_glow());
}

// The chart filled in from the left as a page comes up (the `i`th of the page's charts); at once
// when the page is already up (picture.h picture_fill_in).
inline void area_fill_in(AreaChart *a, uint32_t i = 0) { picture_fill_in(a->picture, i, RISE_MS, RISE_STEP_MS); }

}  // namespace luxtokens_ui
