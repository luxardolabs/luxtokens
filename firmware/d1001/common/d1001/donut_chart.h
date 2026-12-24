// TODAY BY's donut on the page: drawn once by our code into an opaque RGB565 picture
// (donut_render.h) kept off screen, and swept clockwise from twelve o'clock over its bare track in
// the picture LVGL shows, as the page comes up and as it changes to another split. Each frame of the
// sweep copies the part it passes and redraws only that part's box. LVGL draws none of the ring
// itself, and a paint drawn from the same slices keeps the picture it has (ADR-003).
#pragma once

#include <algorithm>
#include <cstdint>
#include <vector>

#include "donut_render.h"
#include "lvgl.h"
#include "motion.h"
#include "picture.h"

namespace luxtokens_ui {

// The sweep's end, all of the ring, in an animation's whole steps.
static const int32_t DONUT_SWEPT = 4096;

struct DonutChart {
  lv_obj_t *frame = nullptr;  // the page's widget the donut fills
  lv_obj_t *box = nullptr;    // the donut's place in the frame: the picture is shown over it
  uint64_t key = 0;           // what the donut was drawn from: a paint with the same key draws nothing
  Picture picture;            // on screen: the donut as far as the sweep has come, its track past it
  Picture done;               // the finished donut (its buffer alone; never shown)
  DonutInput bare;            // the track alone, in the donut's colours
  bool slices = false;        // whether the donut has any
  bool due = false;           // a sweep is owed, once there are slices to sweep in
  int32_t swept = DONUT_SWEPT;  // how far the sweep has come
};

// A donut filling `frame` (a plain widget the page lays out, square). Made once and kept.
inline DonutChart *donut_make(lv_obj_t *frame) {
  DonutChart *c = new DonutChart();
  c->frame = frame;
  c->box = lv_obj_create(frame);
  lv_obj_set_user_data(c->box, c);
  lv_obj_remove_style_all(c->box);
  lv_obj_set_pos(c->box, 0, 0);
  lv_obj_set_size(c->box, 0, 0);
  lv_obj_set_scrollable(c->box, false);
  lv_obj_set_clickable(c->box, false);
  lv_obj_move_background(c->box);
  return c;
}

// FNV-1a over what the picture is drawn from.
inline uint64_t donut_key(int32_t w, int32_t h, const DonutInput &in) {
  uint64_t k = 1469598103934665603ULL;
  auto mix = [&k](uint64_t v) {
    for (int i = 0; i < 8; i++) {
      k ^= (v >> (i * 8)) & 0xFF;
      k *= 1099511628211ULL;
    }
  };
  mix((uint64_t)(uint32_t)w);
  mix((uint64_t)(uint32_t)h);
  mix(in.back);
  mix(in.track);
  for (size_t i = 0; i < in.fractions.size() && i < in.colours.size(); i++) {
    mix((uint64_t)std::lround((double)in.fractions[i] * 1e6));
    mix(in.colours[i]);
  }
  return k;
}

// The picture on screen put at `v` of the sweep from nothing: the bare track, then the part swept.
inline void donut_restart(DonutChart *c, int32_t v) {
  uint16_t *live = (uint16_t *)c->picture.pic->data;
  const uint16_t *done = (const uint16_t *)c->done.pic->data;
  const int32_t w = c->picture.pic->header.w, h = c->picture.pic->header.h;
  const int32_t stride = (int32_t)(c->picture.pic->header.stride / 2);
  c->swept = v;
  if (v >= DONUT_SWEPT) {
    std::copy(done, done + (size_t)stride * (size_t)h, live);
    return;
  }
  donut_render(live, stride, w, h, c->bare);
  donut_sweep(live, done, stride, w, h, 0.0f, (float)v / DONUT_SWEPT);
}

// The sweep at `v` (an animation's exec on the donut's box): on from where it was, only the part it
// passed is copied and drawn again; back, it starts over.
inline void donut_sweep_to(void *o, int32_t v) {
  DonutChart *c = (DonutChart *)lv_obj_get_user_data((lv_obj_t *)o);
  if (c == nullptr || !c->picture.shown || v == c->swept) return;
  if (v < c->swept) {
    donut_restart(c, v);
    lv_obj_invalidate(c->picture.image);
    return;
  }
  const int32_t w = c->picture.pic->header.w, h = c->picture.pic->header.h;
  const DonutBox b = donut_sweep((uint16_t *)c->picture.pic->data, (const uint16_t *)c->done.pic->data,
                                 (int32_t)(c->picture.pic->header.stride / 2), w, h, (float)c->swept / DONUT_SWEPT,
                                 (float)v / DONUT_SWEPT);
  c->swept = v;
  if (b.x2 < b.x1) return;
  lv_area_t at;
  lv_obj_get_coords(c->picture.image, &at);
  lv_area_t part = {at.x1 + b.x1, at.y1 + b.y1, at.x1 + b.x2, at.y1 + b.y2};
  lv_obj_invalidate_area(c->picture.image, &part);
}

// Draw `in` at the frame's size as the page lays it out and show it: as far as a running sweep has
// come, else all of it. `sweep` owes it a sweep from nothing, run by donut_start.
inline void donut_paint(DonutChart *c, const DonutInput &in, bool sweep) {
  lv_obj_update_layout(c->frame);
  const int32_t w = lv_obj_get_content_width(c->frame), h = lv_obj_get_content_height(c->frame);
  const uint64_t key = donut_key(w, h, in);
  c->due = c->due || sweep;
  c->slices = !in.fractions.empty();
  if (c->picture.shown && key == c->key) return;
  c->key = key;
  lv_obj_set_size(c->box, w, h);
  if (w <= 0 || h <= 0 || !picture_buffer(c->picture, w, h, LV_COLOR_FORMAT_RGB565) ||
      !picture_buffer(c->done, w, h, LV_COLOR_FORMAT_RGB565)) {
    picture_hide(c->picture);
    return;
  }
  c->bare.back = in.back;
  c->bare.track = in.track;
  donut_render((uint16_t *)c->done.pic->data, (int32_t)(c->done.pic->header.stride / 2), w, h, in);
  donut_restart(c, c->due && c->slices ? 0 : c->swept);
  picture_show(c->picture, c->box, false);
  lv_obj_move_background(c->picture.image);
}

// The sweep owed, started once there are slices: with the page's other entry animations as it comes
// up (motion.h), at once when the page is already up.
inline void donut_start(DonutChart *c) {
  if (!c->due || !c->slices || !c->picture.shown) return;
  c->due = false;
  if (entering()) {
    motion_run(c->box, donut_sweep_to, 0, DONUT_SWEPT, RISE_MS, 0);
    return;
  }
  donut_sweep_to(c->box, 0);
  // Still waiting for the page to be ready: it sweeps in then.
  if (motion_queue().waiting(c->box, donut_sweep_to)) return;
  lv_anim_t a;
  lv_anim_init(&a);
  lv_anim_set_var(&a, c->box);
  lv_anim_set_exec_cb(&a, donut_sweep_to);
  lv_anim_set_values(&a, 0, DONUT_SWEPT);
  lv_anim_set_duration(&a, RISE_MS);
  lv_anim_set_path_cb(&a, lv_anim_path_ease_out);
  lv_anim_start(&a);
}

}  // namespace luxtokens_ui
