#pragma once
// The theme's shared LVGL styles (style_definitions.yaml th_*), set from GET /config's palette.
// A usage page's widget names its role by carrying one of these styles, so a new palette is applied
// here once and every widget that carries it repaints: no paint script colours a role itself. In a
// dark theme they also carry the web's glow finish (usage_format.h ThemeColours): the page's top
// tinted, cards and bars haloed, charts haloed over their top edge (spark_chart.h chart_glow).

#include <string>

#include "spark_chart.h"
#include "usage_format.h"

namespace luxtokens_ui {

struct ThemeStyles {
  lv_style_t *page, *rule, *dim, *text, *accent, *accent_2, *card, *glow, *accent_text, *warn_text, *on_accent_text, *outline, *panel;
};

// The page's top tint runs this far down (of 255: about the top bar's band), so a chart, whose
// fill fades into the page's colour, never meets the tint.
static const uint8_t PAGE_TINT_STOP = 36;
// The finish's halos, as the web's (input.css data-finish="glow"): a card's 22 px at 24% of the
// accent, a bar's and the brand mark's 8 px at 35%.
static const lv_opa_t CARD_HALO_OPA = 61, GLOW_OPA = 89;

// The glow style, for the bars the paint scripts make (table_widgets.h, paint_breakdown).
inline lv_style_t *&glow_style() {
  static lv_style_t *style = nullptr;
  return style;
}

// A choice button (web_choice.yaml, HOSTS' toggles) as the web page's .toggle: the chosen one
// filled with the accent running into `on_end` (input.css .toggle button.on's gradient) and
// labelled in the page's colour; the others clear, edged in the line, labelled dim.
inline void paint_choice(lv_obj_t *button, lv_obj_t *label, bool on, const ThemeColours &c) {
  lv_obj_set_style_bg_opa(button, on ? LV_OPA_COVER : LV_OPA_TRANSP, 0);
  lv_obj_set_style_bg_color(button, lv_color_hex(c.accent), 0);
  lv_obj_set_style_bg_grad_color(button, lv_color_hex(c.on_end), 0);
  lv_obj_set_style_bg_grad_dir(button, on ? LV_GRAD_DIR_HOR : LV_GRAD_DIR_NONE, 0);
  lv_obj_set_style_border_color(button, lv_color_hex(on ? c.accent : c.rule), 0);
  lv_obj_set_style_text_color(label, lv_color_hex(on ? c.page : c.dim), 0);
}

// A choice button made by a paint script (TRENDS' filters), shaped as web_choice.yaml's: 40 px
// tall, its label centred in `font`; paint_choice colours it. Its label is its first child.
inline lv_obj_t *choice_button(lv_obj_t *parent, const lv_font_t *font) {
  lv_obj_t *b = lv_button_create(parent);
  lv_obj_set_height(b, 40);
  lv_obj_set_width(b, LV_SIZE_CONTENT);
  lv_obj_set_style_pad_hor(b, 14, 0);
  lv_obj_set_style_pad_ver(b, 0, 0);
  lv_obj_set_style_border_width(b, 2, 0);
  lv_obj_set_style_radius(b, 6, 0);
  lv_obj_set_style_shadow_width(b, 0, 0);
  lv_obj_t *l = lv_label_create(b);
  lv_obj_set_style_text_font(l, font, 0);
  lv_obj_center(l);
  return b;
}

// Sets every theme style from the palette, then tells LVGL each changed, so every widget carrying
// one restyles and redraws.
inline void apply_theme(const std::string &palette_json, const ThemeStyles &s) {
  ThemeColours c = theme_colours(palette_json);
  lv_style_set_bg_color(s.page, lv_color_hex(c.page_top));
  lv_style_set_bg_grad_color(s.page, lv_color_hex(c.page));
  lv_style_set_bg_grad_dir(s.page, LV_GRAD_DIR_VER);
  lv_style_set_bg_main_stop(s.page, 0);
  lv_style_set_bg_grad_stop(s.page, PAGE_TINT_STOP);
  lv_style_set_bg_color(s.rule, lv_color_hex(c.rule));
  lv_style_set_text_color(s.dim, lv_color_hex(c.dim));
  lv_style_set_text_color(s.text, lv_color_hex(c.text));
  lv_style_set_bg_color(s.accent, lv_color_hex(c.accent));
  lv_style_set_bg_color(s.accent_2, lv_color_hex(c.accent_2));
  lv_style_set_text_color(s.accent_text, lv_color_hex(c.accent));
  lv_style_set_text_color(s.warn_text, lv_color_hex(theme_colour(palette_json, "warn")));
  lv_style_set_text_color(s.on_accent_text, lv_color_hex(c.page));
  lv_style_set_border_color(s.outline, lv_color_hex(c.rule));
  lv_style_set_bg_color(s.panel, lv_color_hex(c.panel));
  lv_style_set_bg_color(s.card, lv_color_hex(c.panel));
  lv_style_set_border_color(s.card, lv_color_hex(c.edge));
  lv_style_set_shadow_color(s.card, lv_color_hex(c.accent));
  lv_style_set_shadow_opa(s.card, c.glow ? CARD_HALO_OPA : (lv_opa_t) LV_OPA_TRANSP);
  lv_style_set_shadow_color(s.glow, lv_color_hex(c.accent));
  lv_style_set_shadow_opa(s.glow, c.glow ? GLOW_OPA : (lv_opa_t) LV_OPA_TRANSP);
  chart_glow() = c.glow ? c.accent : 0;
  glow_style() = s.glow;
  for (lv_style_t *style : {s.page, s.rule, s.dim, s.text, s.accent, s.accent_2, s.card, s.glow, s.accent_text, s.warn_text, s.on_accent_text, s.outline, s.panel}) {
    lv_obj_report_style_change(style);
  }
}

}  // namespace luxtokens_ui
