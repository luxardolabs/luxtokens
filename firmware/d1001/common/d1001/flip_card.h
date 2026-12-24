// The flip clock's cards (clock_view.h clock_flip): over each digit's box on CLOCK (page_clock.yaml
// ck_h1, ck_h2, ck_m1, ck_m2) a card behind the digit, a split across its middle, and two covers
// that hold the old digit while it flips. paint_clock sets the digit's label to the new digit at
// once and starts the flip with the old one: the top cover shows the old digit's top half and
// shrinks from the card's top to the split, then the bottom cover shows its bottom half and
// shrinks from the split to the card's foot, uncovering the new digit as a split-flap clock's
// falling flap does.
//
// As ADR-003 allows, the motion only moves what is drawn: each frame sets a cover's position and
// height and moves its label, so a frame redraws at most the covers' boxes and never scales a
// glyph. The flip's frames are counted in their own window (flip_window), logged by paint_clock
// once it has run and kept for telemetry (page_frames.h flip).
#pragma once

#include "lvgl.h"
#include "clock_view.h"
#include "motion.h"
#include "motion_queue.h"

namespace luxtokens_ui {

struct FlipCard {
  lv_obj_t *label = nullptr;  // the digit, as the face shows it (the new one, while it flips)
  lv_obj_t *card = nullptr, *split = nullptr;
  lv_obj_t *top = nullptr, *top_label = nullptr;  // the old digit's top half
  lv_obj_t *bottom = nullptr, *bottom_label = nullptr;  // and its bottom half
  int32_t w = 0, h = 0;
};

// The four digits' cards: tens of hours, hours, tens of minutes, minutes.
static const int FLIP_CARDS = 4;
inline FlipCard *flip_cards() {
  static FlipCard cards[FLIP_CARDS];
  return cards;
}

// The frames the flips draw (motion_queue.h FrameWindow), apart from the entry's.
inline FrameWindow &flip_window() {
  static FrameWindow w;
  return w;
}

// What the cards are drawn in: the card, the digits, and the split between the halves.
struct FlipColours {
  uint32_t card = 0, text = 0, split = 0;
  bool operator!=(const FlipColours &o) const { return card != o.card || text != o.text || split != o.split; }
};

// Hides or shows `o`, only when that changes it: LVGL redraws an object whenever it is hidden.
inline void flip_hidden(lv_obj_t *o, bool hidden) {
  if (lv_obj_is_hidden(o) != hidden) lv_obj_set_hidden(o, hidden);
}

// A part of a card: placed by hand in the digit's box, out of its size, filled, hidden.
inline lv_obj_t *flip_part(lv_obj_t *parent, int32_t x, int32_t y, int32_t w, int32_t h, int32_t radius) {
  lv_obj_t *o = lv_obj_create(parent);
  lv_obj_remove_style_all(o);
  lv_obj_set_ignore_layout(o, true);
  lv_obj_set_floating(o, true);
  lv_obj_set_hidden(o, true);
  lv_obj_set_scrollable(o, false);
  lv_obj_set_clickable(o, false);
  lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
  lv_obj_set_style_radius(o, radius, 0);
  lv_obj_set_pos(o, x, y);
  lv_obj_set_size(o, w, h);
  return o;
}

inline lv_obj_t *flip_label(lv_obj_t *parent, const lv_font_t *font, int32_t y) {
  lv_obj_t *l = lv_label_create(parent);
  lv_obj_remove_style_all(l);
  lv_obj_set_style_text_font(l, font, 0);
  lv_obj_set_pos(l, 0, y);
  return l;
}

// Makes `c`'s card over `label`'s box (its parent): a digit of `font` (monospaced) wide, a line of
// it tall. The card goes behind the digit; the covers and the split over it.
inline void flip_build(FlipCard &c, lv_obj_t *label, const lv_font_t *font) {
  c.label = label;
  lv_obj_t *box = lv_obj_get_parent(label);
  c.w = (int32_t)lv_font_get_glyph_width(font, '0', 0);
  c.h = (int32_t)lv_font_get_line_height(font);
  int32_t split = c.h / 2;
  c.card = flip_part(box, 0, 0, c.w, c.h, FLIP_RADIUS);
  lv_obj_move_to_index(c.card, 0);
  c.top = flip_part(box, 0, 0, c.w, split, FLIP_RADIUS);
  c.top_label = flip_label(c.top, font, 0);
  c.bottom = flip_part(box, 0, split, c.w, c.h - split, FLIP_RADIUS);
  c.bottom_label = flip_label(c.bottom, font, -split);
  c.split = flip_part(box, 0, split - FLIP_SPLIT / 2, c.w, FLIP_SPLIT, 0);
}

// Colours every part of `c`.
inline void flip_paint(FlipCard &c, const FlipColours &k) {
  lv_obj_set_style_bg_color(c.card, lv_color_hex(k.card), 0);
  lv_obj_set_style_bg_color(c.top, lv_color_hex(k.card), 0);
  lv_obj_set_style_bg_color(c.bottom, lv_color_hex(k.card), 0);
  lv_obj_set_style_bg_color(c.split, lv_color_hex(k.split), 0);
  lv_obj_set_style_text_color(c.top_label, lv_color_hex(k.text), 0);
  lv_obj_set_style_text_color(c.bottom_label, lv_color_hex(k.text), 0);
}

// The covers where the flip stands, `permille` of FLIP_MS in (clock_view.h flip_edges).
inline void flip_at(FlipCard &c, int32_t permille) {
  FlipEdges e = flip_edges(permille, c.h);
  int32_t split = c.h / 2;
  lv_obj_set_y(c.top, e.top);
  lv_obj_set_height(c.top, split - e.top);
  lv_obj_set_y(c.top_label, -e.top);
  lv_obj_set_y(c.bottom, e.bottom);
  lv_obj_set_height(c.bottom, c.h - e.bottom);
  lv_obj_set_y(c.bottom_label, -e.bottom);
}

inline void flip_step(void *card, int32_t permille) { flip_at(*(FlipCard *)card, permille); }

// The flip has run: the covers go, the new digit stands whole.
inline void flip_done(lv_anim_t *a) {
  FlipCard &c = *(FlipCard *)lv_anim_get_user_data(a);
  flip_hidden(c.top, true);
  flip_hidden(c.bottom, true);
}

// The card shows, or not: with the flip clock on and a digit in its place. A card that goes
// mid-flip ends its flip.
inline void flip_show(FlipCard &c, bool shown) {
  if (!shown) {
    lv_anim_delete(&c, flip_step);
    flip_hidden(c.top, true);
    flip_hidden(c.bottom, true);
  }
  flip_hidden(c.card, !shown);
  flip_hidden(c.split, !shown);
}

// Flips `c` from `from`, the digit its label held, to what the label holds now. A flip still
// running ends first. The flips that start together share one frame window.
inline void flip_start(FlipCard &c, const std::string &from, int screen) {
  static bool hooked = false;
  if (!hooked) {
    hooked = true;
    lv_display_t *disp = lv_display_get_default();
    lv_display_add_event_cb(disp,
                            [](lv_event_t *e) {
                              flip_window().frame_start(lv_tick_get());
                              frame_redraws((lv_display_t *)lv_event_get_target(e), lv_tick_get(), flip_window());
                            },
                            LV_EVENT_REFR_START, nullptr);
    lv_display_add_event_cb(disp, [](lv_event_t *) { flip_window().frame_end(lv_tick_get()); },
                            LV_EVENT_REFR_READY, nullptr);
  }
  lv_anim_delete(&c, flip_step);
  lv_label_set_text(c.top_label, from.c_str());
  lv_label_set_text(c.bottom_label, from.c_str());
  flip_at(c, 0);
  flip_hidden(c.top, false);
  flip_hidden(c.bottom, false);
  if (!flip_window().open) flip_window().start(screen, lv_tick_get(), FLIP_MS);

  lv_anim_t a;
  lv_anim_init(&a);
  lv_anim_set_var(&a, &c);
  lv_anim_set_user_data(&a, &c);
  lv_anim_set_exec_cb(&a, flip_step);
  lv_anim_set_values(&a, 0, 1000);
  lv_anim_set_duration(&a, FLIP_MS);
  lv_anim_set_path_cb(&a, lv_anim_path_linear);
  lv_anim_set_completed_cb(&a, flip_done);
  lv_anim_set_early_apply(&a, false);
  lv_anim_start(&a);
}

}  // namespace luxtokens_ui
