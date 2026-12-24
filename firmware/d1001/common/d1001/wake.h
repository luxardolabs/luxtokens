// A dark screen (the backlight at 0: a level of 0, or the night hours with night_mode off) and the
// touch that wakes it. While it is dark, a transparent shield covers the whole screen on LVGL's top
// layer, above every page, pop-up and the chrome, so the touch that wakes it only wakes it: it does
// not press what is under the finger, and it is not a swipe. A touch on the shield lights the screen
// for WAKE_MS (rotation.h backlight_level); rotation_tick.yaml darkens it again after.
#pragma once

#include <cstdint>

#include "lvgl.h"
#include "rotation.h"

namespace luxtokens_ui {

struct Wake {
  lv_obj_t *shield = nullptr;
  uint32_t until = 0;  // millis() the touch's light lasts to; 0: no touch has woken it
  bool dark = false;   // the backlight is off now
  bool relight = false;  // a level changed by hand: rotation_tick applies the schedule at once
};

inline Wake &wake() {
  static Wake w;
  return w;
}

// Whether a touch has the screen lit now.
inline bool woken(uint32_t now) {
  const Wake &w = wake();
  return w.until != 0 && !reached(now, w.until);
}

// Make the shield once; `on_wake` runs on a touch on it.
inline void wake_make(void (*on_wake)()) {
  Wake &w = wake();
  if (w.shield != nullptr) return;
  w.shield = lv_obj_create(lv_layer_top());
  lv_obj_remove_style_all(w.shield);
  lv_obj_set_size(w.shield, LV_PCT(100), LV_PCT(100));
  lv_obj_set_scrollable(w.shield, false);
  lv_obj_set_clickable(w.shield, true);
  lv_obj_set_hidden(w.shield, true);
  lv_obj_add_event_cb(
      w.shield, [](lv_event_t *e) { ((void (*)())lv_event_get_user_data(e))(); }, LV_EVENT_PRESSED, (void *)on_wake);
}

// The screen dark or lit: the shield over everything while it is dark, gone while it is lit.
inline void wake_dark(bool dark) {
  Wake &w = wake();
  w.dark = dark;
  if (w.shield == nullptr) return;
  if (dark) {
    lv_obj_set_hidden(w.shield, false);
    lv_obj_move_foreground(w.shield);
  } else {
    lv_obj_set_hidden(w.shield, true);
  }
}

}  // namespace luxtokens_ui
