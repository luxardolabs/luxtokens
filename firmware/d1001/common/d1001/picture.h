#pragma once
// A chart drawn once into a picture, and the picture shown in its place (ADR-003): a frame that
// redraws the chart's area copies the picture instead of drawing the chart again. A bar chart is
// drawn into it by LVGL's snapshot (picture_take: the chart and what covers it, into a buffer in
// PSRAM, LVGL's allocator); an area chart by our own code (area_chart.h: picture_buffer, then
// picture_show). A page coming up uncovers
// the picture from the left (a chart filling in) or from the bottom (a chart's bars rising): only
// the strip between the old edge and the new one is drawn again each frame.

#include <algorithm>
#include <cstdint>

#include "lvgl.h"
#include "lvgl_private.h"
#include "motion.h"

namespace luxtokens_ui {

struct Picture {
  lv_obj_t *chart = nullptr;  // what is drawn into the picture; hidden while the picture shows
  lv_obj_t *image = nullptr;  // the picture, in the chart's parent (one with no layout) at its place
  lv_draw_buf_t *pic = nullptr;
  bool shown = false;  // whether the picture shows in the chart's place
  bool rises = false;  // uncovered from the bottom; else from the left
  int32_t reveal = 0;  // how much of it shows (px), up to `full`
  int32_t full = 0;    // the chart's height when it rises, else its width
};

// The picture drawn only up to `reveal` px from the chart's left, or up from its bottom
// (LV_EVENT_DRAW_MAIN_BEGIN narrows the layer's clip; LV_EVENT_DRAW_MAIN_END puts it back).
inline void picture_clip(lv_event_t *e) {
  Picture *p = (Picture *)lv_event_get_user_data(e);
  lv_layer_t *layer = lv_event_get_layer(e);
  if (p == nullptr || layer == nullptr) return;
  static lv_area_t kept;
  if (lv_event_get_code(e) == LV_EVENT_DRAW_MAIN_BEGIN) {
    kept = layer->_clip_area;
    if (p->reveal >= p->full) return;
    lv_area_t c;
    lv_obj_get_coords(p->chart, &c);
    if (p->rises) {
      layer->_clip_area.y1 = std::max(layer->_clip_area.y1, c.y2 - p->reveal + 1);
    } else {
      layer->_clip_area.x2 = std::min(layer->_clip_area.x2, c.x1 + p->reveal - 1);
    }
  } else {
    layer->_clip_area = kept;
  }
}

// The picture uncovered to `v` px (an animation's exec on the image): the strip between the old
// edge and the new one is all that is drawn again.
inline void picture_reveal(void *o, int32_t v) {
  Picture *p = (Picture *)lv_obj_get_user_data((lv_obj_t *)o);
  if (p == nullptr) return;
  const int32_t was = p->reveal;
  p->reveal = std::max((int32_t)0, std::min(v, p->full));
  if (p->reveal == was) return;
  lv_area_t c, strip;
  lv_obj_get_coords(p->chart, &c);
  strip = c;
  const int32_t lo = std::min(was, p->reveal), hi = std::max(was, p->reveal);
  if (p->rises) {
    strip.y1 = c.y2 - hi + 1;
    strip.y2 = c.y2 - lo;
  } else {
    strip.x1 = c.x1 + lo;
    strip.x2 = c.x1 + hi - 1;
  }
  lv_obj_invalidate_area(lv_obj_get_parent(p->image), &strip);
}

// The picture's buffer, `w` × `h` in `cf`, made or reshaped (LVGL's allocator: PSRAM); false when
// it cannot be had.
inline bool picture_buffer(Picture &p, int32_t w, int32_t h, lv_color_format_t cf) {
  if (p.pic != nullptr && lv_draw_buf_reshape(p.pic, cf, (uint32_t)w, (uint32_t)h, LV_STRIDE_AUTO) == nullptr) {
    lv_draw_buf_destroy(p.pic);
    p.pic = nullptr;
  }
  if (p.pic == nullptr) p.pic = lv_draw_buf_create((uint32_t)w, (uint32_t)h, cf, LV_STRIDE_AUTO);
  return p.pic != nullptr;
}

// The picture hidden: one that could not be drawn shows nothing.
inline void picture_hide(Picture &p) {
  p.shown = false;
  if (p.image != nullptr) lv_obj_set_hidden(p.image, true);
}

// The picture (its buffer drawn) shown, all of it, over `place` (an object in a parent with no
// layout, laid out at the picture's size), `place` itself hidden; uncovered from the bottom when
// `rises`, else from the left.
inline void picture_show(Picture &p, lv_obj_t *place, bool rises) {
  lv_obj_update_layout(place);  // its size as set: LVGL applies a new size at the next layout
  p.chart = place;
  p.rises = rises;
  p.shown = true;
  if (p.image == nullptr) {
    p.image = lv_image_create(lv_obj_get_parent(place));
    lv_obj_set_clickable(p.image, false);
    lv_obj_set_user_data(p.image, &p);
    lv_obj_add_event_cb(p.image, picture_clip, LV_EVENT_DRAW_MAIN_BEGIN, &p);
    lv_obj_add_event_cb(p.image, picture_clip, LV_EVENT_DRAW_MAIN_END, &p);
  }
  lv_image_set_src(p.image, nullptr);
  lv_image_set_src(p.image, p.pic);
  // A snapshot takes the object's draw margin (a line's halo past its edges) all round.
  const int32_t ext = ((int32_t)p.pic->header.w - lv_obj_get_width(place)) / 2;
  lv_obj_set_pos(p.image, lv_obj_get_x(place) - ext, lv_obj_get_y(place) - ext);
  lv_obj_set_hidden(p.image, false);
  lv_obj_set_hidden(place, true);
  p.full = rises ? lv_obj_get_height(place) : lv_obj_get_width(place);
  p.reveal = p.full;  // all of it, until a page coming up uncovers it (picture_fill_in)
}

// `chart` (laid out at its size) drawn into the picture by LVGL's snapshot and the picture shown,
// all of it, in its place; false, and the chart itself shown, when the picture cannot be taken.
inline bool picture_take(Picture &p, lv_obj_t *chart, bool rises) {
  if (p.image != nullptr) lv_obj_set_hidden(p.image, true);
  lv_obj_set_hidden(chart, false);
  lv_obj_update_layout(chart);
  const int32_t w = lv_obj_get_width(chart), h = lv_obj_get_height(chart);
  bool ok = false;
  if (w > 0 && h > 0) {
    if (p.pic != nullptr && lv_snapshot_reshape_draw_buf(chart, p.pic) != LV_RESULT_OK) {
      lv_draw_buf_destroy(p.pic);
      p.pic = nullptr;
    }
    if (p.pic == nullptr) p.pic = lv_snapshot_create_draw_buf(chart, LV_COLOR_FORMAT_ARGB8888);
    ok = p.pic != nullptr && lv_snapshot_take_to_draw_buf(chart, LV_COLOR_FORMAT_ARGB8888, p.pic) == LV_RESULT_OK;
  }
  if (!ok) {
    p.chart = chart;
    p.shown = false;
    return false;
  }
  picture_show(p, chart, rises);
  return true;
}

// The picture uncovered from nothing as a page comes up (the `i`th, `step` after the one before),
// in `ms`; all of it at once when the page is already up.
inline void picture_fill_in(Picture &p, uint32_t i, uint32_t ms, uint32_t step) {
  if (!p.shown) return;
  if (!entering()) {
    // Still waiting to be uncovered: it is uncovered to all of it instead.
    if (motion_queue().retarget(p.image, picture_reveal, p.full)) return;
    lv_anim_delete(p.image, picture_reveal);
    picture_reveal(p.image, p.full);
    return;
  }
  motion_run(p.image, picture_reveal, 0, p.full, ms, i * step);
}

}  // namespace luxtokens_ui
