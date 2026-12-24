// ACTIVE NOW's context chart (sessions_view.h context_plot) on the page: drawn by our code into one
// opaque RGB565 picture (context_render.h), which LVGL shows as an image and uncovers from the left
// as the page comes up (picture.h), as the area charts are (area_chart.h). A paint with the same
// size, lines and colours as the picture keeps it (ADR-003).
#pragma once

#include <cmath>
#include <cstdint>

#include "context_render.h"
#include "lvgl.h"
#include "motion.h"
#include "picture.h"

namespace luxtokens_ui {

struct ContextChart {
  lv_obj_t *frame = nullptr;  // the page's widget the chart fills
  lv_obj_t *box = nullptr;    // the chart's place in the frame: the picture is shown over it
  uint64_t key = 0;           // what the picture was drawn from (context_paint_key)
  Picture picture;
};

inline ContextChart *context_make(lv_obj_t *frame) {
  ContextChart *c = new ContextChart();
  c->frame = frame;
  c->box = lv_obj_create(frame);
  lv_obj_remove_style_all(c->box);
  lv_obj_set_pos(c->box, 0, 0);
  lv_obj_set_size(c->box, 0, 0);
  lv_obj_set_scrollable(c->box, false);
  lv_obj_set_clickable(c->box, false);
  return c;
}

// A hash of everything the picture is drawn from: each line's tokens to the thousand, as the
// answer sends them.
inline uint64_t context_paint_key(int32_t w, int32_t h, const ContextRenderInput &in) {
  uint64_t k = 1469598103934665603ull;
  auto mix = [&](uint64_t v) {
    for (int i = 0; i < 8; i++) {
      k ^= (v >> (8 * i)) & 0xff;
      k *= 1099511628211ull;
    }
  };
  mix((uint32_t)w);
  mix((uint32_t)h);
  mix((uint64_t)std::llround(in.plot.top));
  mix(in.plot.warn ? 1 : 0);
  mix(in.plot.lines.size());
  for (const ContextLine &l : in.plot.lines) {
    mix((uint32_t)l.colour);
    mix(l.main ? 1 : 0);
    for (double t : l.tokens) mix(std::isnan(t) ? ~0ull : (uint64_t)std::llround(t));
  }
  mix(in.back);
  mix(in.grid);
  mix(in.warn);
  for (uint32_t c : in.colours) mix(c);
  return k;
}

// The chart drawn at `w` × `h` (the frame's content size, which the page lays out) into its
// picture and shown; hidden when it cannot be had.
inline void context_paint(ContextChart *c, int32_t w, int32_t h, const ContextRenderInput &in) {
  const uint64_t key = context_paint_key(w, h, in);
  if (c->picture.shown && key == c->key) return;
  c->key = key;
  lv_obj_set_size(c->box, w, h);
  if (w <= 0 || h <= 0 || !picture_buffer(c->picture, w, h, LV_COLOR_FORMAT_RGB565)) {
    picture_hide(c->picture);
    return;
  }
  context_render((uint16_t *)c->picture.pic->data, (int32_t)(c->picture.pic->header.stride / 2), w, h, in);
  picture_show(c->picture, c->box, false);
}

// The chart filled in from the left as the page comes up; at once when the page is already up.
inline void context_fill_in(ContextChart *c) { picture_fill_in(c->picture, 0, RISE_MS, RISE_STEP_MS); }

}  // namespace luxtokens_ui
