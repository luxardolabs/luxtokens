// Motion, as the web page's (input.css "Motion"): a page draws itself in as it comes up, once, and
// its refreshes animate nothing. rotation_show sets entering() around the paint a new page gets, and
// starts its animations (motion_flush) once the page's read is in; the paint scripts set their sizes
// through these helpers, which animate only then: a chart fills
// in from the left, a bar grows to its length, the bars of a chart rise, heatmap cells and cards
// fade up, each after the one before.
#pragma once

#include "lvgl.h"
#include "lvgl_private.h"
#include "motion_queue.h"

namespace luxtokens_ui {

// A chart fills in, and a chart's bars rise, in RISE_MS, RISE_STEP_MS after the chart before:
// charts the same width finish in the order they start. A row of a table's bars grows in ROW_MS,
// ROW_STEP_MS after the row above, so each row finishes after the one above whatever the bars'
// lengths and the rows build out top to bottom: in the same time, the short bars at the bottom
// would finish first. Cells appear POP_STEP_MS apart. Only the data moves: cards, frames,
// gridlines and labels are still from the first frame.
static const uint32_t RISE_MS = 600, RISE_STEP_MS = 22;
static const uint32_t ROW_MS = 160, ROW_STEP_MS = 120;
static const uint32_t POP_STEP_MS = 3;

inline void motion_width(void *o, int32_t v) { lv_obj_set_width((lv_obj_t *)o, v); }
inline void motion_opa(void *o, int32_t v) { lv_obj_set_style_opa((lv_obj_t *)o, (lv_opa_t)v, 0); }

// The areas LVGL has marked for the frame it is starting (LV_EVENT_REFR_START), noted in a frame
// window (the entry's, or the flip clock's): what each animation frame costs to draw follows from
// what it redraws.
inline void frame_redraws(lv_display_t *disp, uint32_t now, FrameWindow &window = frame_window()) {
  uint64_t px = 0;
  int32_t x1 = INT32_MAX, y1 = INT32_MAX, x2 = INT32_MIN, y2 = INT32_MIN;
  for (uint32_t i = 0; i < disp->inv_p; i++) {
    const lv_area_t &a = disp->inv_areas[i];
    px += lv_area_get_size(&a);
    x1 = a.x1 < x1 ? a.x1 : x1;
    y1 = a.y1 < y1 ? a.y1 : y1;
    x2 = a.x2 > x2 ? a.x2 : x2;
    y2 = a.y2 > y2 ? a.y2 : y2;
  }
  if (px == 0) return;
  window.redraws(now, px > UINT32_MAX ? UINT32_MAX : (uint32_t)px, x1, y1, x2 - x1 + 1, y2 - y1 + 1);
}

// An entry animation: held at `from` until motion_flush starts it (motion_queue.h).
inline void motion_run(lv_obj_t *o, lv_anim_exec_xcb_t exec, int32_t from, int32_t to, uint32_t ms, uint32_t delay) {
  lv_anim_delete(o, exec);
  motion_queue().queue({o, exec, from, to, ms, delay});
}

// Starts every waiting entry animation (rotation_show, once the page's read is in): from now, so the
// work before it does not use up their time.
inline void motion_flush() {
  motion_queue().flush([](const Motion &m) {
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, m.o);
    lv_anim_set_exec_cb(&a, m.exec);
    lv_anim_set_values(&a, m.from, m.to);
    lv_anim_set_duration(&a, m.ms);
    lv_anim_set_delay(&a, m.delay);
    lv_anim_set_path_cb(&a, lv_anim_path_ease_out);
    // Each one already stands at its start (queue applied it): applying it again here would mark
    // every animated object dirty at once, and past LVGL's 32 dirty areas (LV_INV_BUF_SIZE) the
    // whole screen is redrawn, as WHEN's 192 cells and bars did on their first frame.
    lv_anim_set_early_apply(&a, false);
    lv_anim_start(&a);
  });
}

// The page is left before its flush (rotation_show again): what waited is put at its end.
inline void motion_settle() { motion_queue().settle(); }

// `o`'s width: grown to `width` from nothing (the `i`th row of bars) in `ms`, `step` after the row
// above, as a page comes up, else set.
inline void grow_width(lv_obj_t *o, int32_t width, uint32_t i = 0, uint32_t ms = ROW_MS,
                       uint32_t step = ROW_STEP_MS) {
  if (!entering()) {
    // Still waiting to grow in: it grows to this width instead.
    if (motion_queue().retarget(o, motion_width, width)) return;
    lv_anim_delete(o, motion_width);
    lv_obj_set_width(o, width);
    return;
  }
  motion_run(o, motion_width, 0, width, ms, i * step);
}

// A heatmap cell or an hour's bar (the `i`th): shown at its full colour as a page comes up, each
// a step after the one before, so each is drawn once rather than on every frame of a fade (ADR-003).
inline void pop_in(lv_obj_t *o, uint32_t i) {
  if (!entering()) return;
  motion_run(o, motion_opa, 0, 255, 1, i * POP_STEP_MS);
}

// A heatmap cell shown, at its full colour, `delay` ms after its page's motion starts
// (motion_queue.h rain_delays: by value, highest first, as luxwx's calendar plays it). It appears
// rather than fades, so each cell is drawn once, not on every frame of a fade (ADR-003).
inline void pop_in_after(lv_obj_t *o, uint32_t delay) {
  if (!entering()) return;
  motion_run(o, motion_opa, 0, 255, 1, delay);
}

// A chart's bars risen from its baseline: its value axis eased from twenty times `scale` down to it.
// Each frame redraws every bar, so it is only what a chart falls back to when its picture cannot be
// taken (TRENDS, MONTH: picture.h uncovers the picture from the foot instead, ADR-003).
inline void motion_axis(void *o, int32_t v) {
  lv_obj_t *chart = (lv_obj_t *)o;
  lv_chart_set_axis_range(chart, LV_CHART_AXIS_PRIMARY_Y, 0, v);
  lv_chart_refresh(chart);
}
inline void rise_chart(lv_obj_t *chart, int32_t scale) {
  if (!entering()) {
    // Still waiting to rise: it rises to this scale, from its start again (the paint set the scale).
    if (Motion *m = motion_queue().find(chart, motion_axis)) {
      m->from = scale * 20;
      m->to = scale;
      motion_axis(chart, m->from);
      return;
    }
    lv_anim_delete(chart, motion_axis);
    return;
  }
  motion_run(chart, motion_axis, scale * 20, scale, RISE_MS, 0);
}

}  // namespace luxtokens_ui
