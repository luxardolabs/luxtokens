// Stand-ins for the LVGL calls of wake.h's touch shield.
#pragma once
#include <cstdint>
struct lv_obj_t { int x; }; struct lv_event_t { int x; };
#define LV_PCT(x) (x)
enum { LV_EVENT_PRESSED };
static inline lv_obj_t *lv_layer_top() { return nullptr; }
static inline lv_obj_t *lv_obj_create(lv_obj_t *) { static lv_obj_t o; return &o; }
#define lv_obj_remove_style_all(...) do {} while (0)
#define lv_obj_set_size(...) do {} while (0)
#define lv_obj_set_scrollable(...) do {} while (0)
#define lv_obj_set_clickable(...) do {} while (0)
#define lv_obj_set_hidden(...) do {} while (0)
#define lv_obj_move_foreground(...) do {} while (0)
static inline void *lv_event_get_user_data(lv_event_t *) { return nullptr; }
template<typename F> void lv_obj_add_event_cb(lv_obj_t *, F, int, void *) {}
static inline uint32_t lv_display_get_inactive_time(void *) { return 3600000; }
