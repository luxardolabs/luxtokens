// What every usage screen shows over its page, on LVGL's top layer, made once: the page dots (one
// per rotation slot, the shown one in the accent), the countdown line along the bottom edge (as
// luxwx's kiosk progress bar: it fills across the screen over the page's show time), and the pause
// button and the gear (the display panel, modal_settings.yaml) at the top right, in the spaces the
// top bar keeps for them (web_top.yaml). And the top bar's
// live dot, which pulses while the figures are live. rotation_show and rotation_tick drive them
// from rotation.h.
#pragma once

#include <initializer_list>

#include "lvgl.h"
#include "rotation.h"

namespace luxtokens_ui {

// The countdown line's height (px), along the screen's bottom edge.
static const lv_coord_t COUNTDOWN_H = 1;
// The pause button's and the gear's square, each in a spacer the top bar keeps (web_top.yaml): the
// pause button 8 px in from the right edge, the gear GEAR_GAP left of it.
static const lv_coord_t PAUSE_SIZE = 40;
static const lv_coord_t GEAR_GAP = 10;
// The live marker's breath, as the web page's .live.ok (input.css "breathe"): one breath (ms) and
// its faintest opacity (55%).
static const uint32_t PULSE_MS = 2800;
static const lv_opa_t PULSE_LOW = 140;

// Material Design Icons' pause, play and cog (common/fonts.yaml font_control).
static const char *const ICON_PAUSE = "\U000F03E4";
static const char *const ICON_PLAY = "\U000F040A";
static const char *const ICON_GEAR = "\U000F0493";

struct Chrome {
  lv_obj_t *dots = nullptr;
  lv_obj_t *dot[DOTS_MAX] = {};
  lv_obj_t *line = nullptr;
  lv_obj_t *pause = nullptr;
  lv_obj_t *pause_icon = nullptr;
  lv_obj_t *gear = nullptr;
  lv_obj_t *gear_icon = nullptr;
  bool counting = false;  // the line's fill is animating to the end of the page's time
  uint32_t ends_at = 0;   // ... which is then (millis())
};

inline Chrome &chrome() {
  static Chrome c;
  return c;
}

inline lv_obj_t *chrome_box(lv_obj_t *parent) {
  lv_obj_t *o = lv_obj_create(parent);
  lv_obj_remove_style_all(o);
  lv_obj_set_scrollable(o, false);
  lv_obj_set_clickable(o, false);
  return o;
}

inline void chrome_show(lv_obj_t *o, bool shown) {
  if (o == nullptr) return;
  lv_obj_set_hidden(o, !shown);
}

// A square outlined button on the top layer at the top right, `right` px in from the edge, holding
// `icon`; `on_tap` runs on a tap.
inline lv_obj_t *chrome_button(lv_obj_t *top, lv_coord_t right, const lv_font_t *icon_font, const char *icon,
                               lv_obj_t **icon_label, void (*on_tap)()) {
  lv_obj_t *b = chrome_box(top);
  lv_obj_set_size(b, PAUSE_SIZE, PAUSE_SIZE);
  lv_obj_align(b, LV_ALIGN_TOP_RIGHT, -right, 6);
  lv_obj_set_style_radius(b, 8, 0);
  lv_obj_set_style_border_width(b, 2, 0);
  lv_obj_set_clickable(b, true);
  lv_obj_set_ext_click_area(b, GEAR_GAP / 2);
  *icon_label = lv_label_create(b);
  lv_obj_set_style_text_font(*icon_label, icon_font, 0);
  lv_label_set_text(*icon_label, icon);
  lv_obj_center(*icon_label);
  lv_obj_add_event_cb(
      b, [](lv_event_t *e) { ((void (*)())lv_event_get_user_data(e))(); }, LV_EVENT_CLICKED, (void *)on_tap);
  return b;
}

// Make the chrome once; `icon_font` holds the pause, play and cog glyphs; `on_pause` and `on_gear`
// run on a tap of their button.
inline Chrome &chrome_make(const lv_font_t *icon_font, void (*on_pause)(), void (*on_gear)()) {
  Chrome &c = chrome();
  if (c.dots != nullptr) return c;
  lv_obj_t *top = lv_layer_top();

  c.dots = chrome_box(top);
  lv_obj_set_size(c.dots, LV_SIZE_CONTENT, 10);
  lv_obj_align(c.dots, LV_ALIGN_BOTTOM_MID, 0, -12);
  lv_obj_set_flex_flow(c.dots, LV_FLEX_FLOW_ROW);
  lv_obj_set_style_pad_column(c.dots, 10, 0);
  for (int i = 0; i < DOTS_MAX; i++) {
    c.dot[i] = chrome_box(c.dots);
    lv_obj_set_size(c.dot[i], 10, 10);
    lv_obj_set_style_radius(c.dot[i], LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_opa(c.dot[i], LV_OPA_COVER, 0);
  }

  c.line = chrome_box(top);
  lv_obj_set_size(c.line, 0, COUNTDOWN_H);
  lv_obj_align(c.line, LV_ALIGN_BOTTOM_LEFT, 0, 0);
  lv_obj_set_style_bg_opa(c.line, LV_OPA_80, 0);
  lv_obj_set_hidden(c.line, true);

  c.pause = chrome_button(top, 8, icon_font, ICON_PAUSE, &c.pause_icon, on_pause);
  c.gear = chrome_button(top, 8 + PAUSE_SIZE + GEAR_GAP, icon_font, ICON_GEAR, &c.gear_icon, on_gear);
  return c;
}

// The chrome's colours from the palette: the dots (`on` the shown slot), the line, the button.
inline void chrome_paint(const Rotation &r, uint32_t on, uint32_t off, uint32_t dim, uint32_t line) {
  Chrome &c = chrome();
  if (c.dots == nullptr) return;
  for (int i = 0; i < DOTS_MAX; i++) {
    chrome_show(c.dot[i], (size_t)i < r.slots.size());
    lv_obj_set_style_bg_color(c.dot[i], lv_color_hex((size_t)i == r.index ? on : off), 0);
  }
  lv_obj_set_style_bg_color(c.line, lv_color_hex(on), 0);
  lv_obj_set_style_border_color(c.pause, lv_color_hex(r.paused ? on : line), 0);
  lv_obj_set_style_text_color(c.pause_icon, lv_color_hex(r.paused ? on : dim), 0);
  lv_label_set_text(c.pause_icon, r.paused ? ICON_PLAY : ICON_PAUSE);
  lv_obj_set_style_border_color(c.gear, lv_color_hex(line), 0);
  lv_obj_set_style_text_color(c.gear_icon, lv_color_hex(dim), 0);
  lv_obj_move_foreground(c.dots);
  lv_obj_move_foreground(c.line);
  lv_obj_move_foreground(c.pause);
  lv_obj_move_foreground(c.gear);
}

// Whether any of the pop-ups on the top layer is shown.
inline bool popup_open(std::initializer_list<lv_obj_t *> popups) {
  for (lv_obj_t *o : popups) {
    if (o != nullptr && !lv_obj_is_hidden(o)) return true;
  }
  return false;
}

inline void chrome_line_width(void *o, int32_t v) { lv_obj_set_width((lv_obj_t *)o, v); }

// Over a usage screen the chrome shows; the line fills to the screen's width over what is left of
// the page's time while the rotation turns, and is hidden while it does not.
inline void chrome_tick(bool usage, const Countdown &cd) {
  Chrome &c = chrome();
  if (c.dots == nullptr) return;
  chrome_show(c.dots, usage);
  chrome_show(c.pause, usage);
  chrome_show(c.gear, usage);
  bool turning = usage && cd.turning;
  chrome_show(c.line, turning);
  if (!turning) {
    if (c.counting) lv_anim_delete(c.line, chrome_line_width);
    c.counting = false;
    return;
  }
  if (c.counting && c.ends_at == cd.ends_at) return;
  c.counting = true;
  c.ends_at = cd.ends_at;
  int32_t width = lv_display_get_horizontal_resolution(lv_display_get_default());
  lv_anim_t a;
  lv_anim_init(&a);
  lv_anim_set_var(&a, c.line);
  lv_anim_set_exec_cb(&a, chrome_line_width);
  lv_anim_set_values(&a, (int32_t)(cd.done * width), width);
  lv_anim_set_duration(&a, cd.left_ms > 0 ? cd.left_ms : 1);
  lv_anim_set_path_cb(&a, lv_anim_path_linear);
  lv_anim_start(&a);
}

// A new page: the line starts again from empty on the next tick.
inline void chrome_restart() {
  Chrome &c = chrome();
  if (c.line == nullptr) return;
  lv_anim_delete(c.line, chrome_line_width);
  lv_obj_set_width(c.line, 0);
  c.counting = false;
}

inline void pulse_opa(void *o, int32_t v) { lv_obj_set_style_opa((lv_obj_t *)o, (lv_opa_t)v, 0); }

// One breath on `o`, repeating, unless it already breathes.
inline void breathe(lv_obj_t *o) {
  if (lv_anim_get(o, pulse_opa) != nullptr) return;
  lv_anim_t a;
  lv_anim_init(&a);
  lv_anim_set_var(&a, o);
  lv_anim_set_exec_cb(&a, pulse_opa);
  lv_anim_set_values(&a, LV_OPA_COVER, PULSE_LOW);
  lv_anim_set_duration(&a, PULSE_MS / 2);
  lv_anim_set_reverse_duration(&a, PULSE_MS / 2);
  lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
  lv_anim_set_path_cb(&a, lv_anim_path_ease_in_out);
  lv_anim_start(&a);
}

inline void hold_breath(lv_obj_t *o) {
  lv_anim_delete(o, pulse_opa);
  lv_obj_set_style_opa(o, LV_OPA_COVER, 0);
}

// The top bar's live marker: `text` in the label, and the dot before it (web_top.yaml's
// ${prefix}_dot) in the same colour, both breathing while live and steady while stale.
inline void live_paint(lv_obj_t *label, const std::string &text, bool stale, uint32_t ok, uint32_t warn) {
  uint32_t colour = stale ? warn : ok;
  lv_label_set_text(label, text.c_str());
  lv_obj_set_style_text_color(label, lv_color_hex(colour), 0);
  lv_obj_t *dot = lv_obj_get_sibling(label, -1);
  if (dot != nullptr) lv_obj_set_style_bg_color(dot, lv_color_hex(colour), 0);
  for (lv_obj_t *o : {label, dot}) {
    if (o == nullptr) continue;
    if (stale) hold_breath(o);
    else breathe(o);
  }
}

}  // namespace luxtokens_ui
