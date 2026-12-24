// How the usage pages show what the server sends: the web page's formats
// (app/web/template_filters.py), and the theme's colours from the palette GET /config sends.
// Figures are doubles, as the server's Python floats are, so they round the same way.
#pragma once

#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "spark_chart.h"

namespace luxtokens_ui {

// Unknown (null from the server, or never read) is shown as an en dash, as on the web page.
static const char *const UNKNOWN = "–";

// The largest dollar figure shown, as the server's MAX_USD (usage_core_service): past it, or not
// finite, a figure is unknown.
static const double MAX_USD = 1e9;

inline bool sane_usd(double value) { return std::isfinite(value) && std::fabs(value) <= MAX_USD; }

// A printf'd number with Python's `,` thousands separators in its whole part: "1234.5" ->
// "1,234.5", "-1234" -> "-1,234".
inline std::string grouped(const std::string &number) {
  size_t start = (!number.empty() && number[0] == '-') ? 1 : 0;
  size_t dot = number.find('.');
  if (dot == std::string::npos) dot = number.size();
  std::string out = number.substr(0, start);
  for (size_t i = start; i < dot; i++) {
    out += number[i];
    size_t left = dot - 1 - i;
    if (left > 0 && left % 3 == 0) out += ',';
  }
  return out + number.substr(dot);
}

// API-equivalent dollars to the cent with thousands separators: $0.06, $1,234.50, -$0.12. Rounded
// by printf's correctly rounded conversion of the exact double, as Python's format is (0.125 is
// $0.12); negative only when it rounds below zero, as the web page's usd filter.
inline std::string usd(double value) {
  if (!sane_usd(value)) return UNKNOWN;
  char buf[32];
  snprintf(buf, sizeof(buf), "%.2f", value);
  std::string s(buf);
  bool negative = !s.empty() && s[0] == '-';
  if (negative) s.erase(0, 1);
  if (s == "0.00") negative = false;
  return std::string(negative ? "-$" : "$") + grouped(s);
}

// A whole percent, as the web page's pct0 (f"{value:.0f}%"): 42%; never "-0%".
inline std::string pct0(double value) {
  if (!std::isfinite(value)) return UNKNOWN;
  char buf[32];
  snprintf(buf, sizeof(buf), "%.0f", value);
  std::string s(buf);
  if (s == "-0") s = "0";
  return s + "%";
}

// Each amount as a percent of their total, held to 0-100, as the web page's _shares and _percent
// (dashboard_view_service): all unknown (NaN) when any amount is unknown or the total is past
// MAX_USD, so no bar is a share of a figure the page hides; 0 when the total is not positive.
inline std::vector<double> shares(const std::vector<double> &amounts) {
  double total = 0;
  bool known = true;
  for (double a : amounts) {
    if (!std::isfinite(a)) known = false;
    else total += a;
  }
  if (!known || !sane_usd(total)) return std::vector<double>(amounts.size(), NAN);
  std::vector<double> out;
  for (double a : amounts) {
    double p = total > 0 ? 100.0 * a / total : 0.0;
    out.push_back((p < 0 ? 0.0 : p > 100 ? 100.0 : p) + 0.0);
  }
  return out;
}

// Seconds since the epoch of a UTC calendar time (y, m 1-12, d, H, M, S), whatever the device's
// TZ: mktime would read it as local time. Days from the civil date, Howard Hinnant's algorithm.
inline long long utc_epoch(int y, int m, int d, int hh, int mm, int ss) {
  y -= m <= 2;
  long long era = (y >= 0 ? y : y - 399) / 400;
  long long yoe = y - era * 400;
  long long doy = (153LL * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  long long doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  long long days = era * 146097 + doe - 719468;
  return days * 86400 + hh * 3600LL + mm * 60LL + ss;
}

// A string as the inside of a JSON string literal (an error's detail may hold anything).
inline std::string json_escape(const std::string &in) {
  std::string out;
  for (unsigned char c : in) {
    if (c == '"' || c == '\\') {
      out += '\\';
      out += (char)c;
    } else if (c < 0x20) {
      char buf[8];
      snprintf(buf, sizeof(buf), "\\u%04x", c);
      out += buf;
    } else {
      out += (char)c;
    }
  }
  return out;
}

// The colour a palette names: `palette_json` is GET /config's palette ({"bg": "#0d1014", …}),
// `name` a CSS variable without its `--`. `fallback` (0xRRGGBB) when it names none.
inline uint32_t colour(const std::string &palette_json, const char *name, uint32_t fallback) {
  std::string key = std::string("\"") + name + "\"";
  size_t at = palette_json.find(key);
  if (at == std::string::npos) return fallback;
  size_t hash = palette_json.find('#', at + key.size());
  if (hash == std::string::npos || hash + 7 > palette_json.size()) return fallback;
  std::string hex = palette_json.substr(hash + 1, 6);
  for (char c : hex) {
    if (!isxdigit((unsigned char)c)) return fallback;
  }
  return (uint32_t)strtoul(hex.c_str(), nullptr, 16);
}

// Ember dark (app/static/css/themes.css), the web page's default theme: what a palette key is
// before GET /config sends the device's own palette. 0 for a key it does not define.
inline uint32_t ember(const std::string &key) {
  static const struct { const char *key; uint32_t rgb; } table[] = {
      {"bg", 0x0d1014},       {"panel", 0x141920},  {"line", 0x222a33},      {"text", 0xd6dde5},
      {"dim", 0x7d8a98},      {"accent", 0xe8a54b}, {"accent-2", 0xfd9189},  {"ok", 0x4fc08d},
      {"warn", 0xe0675a},     {"seg-1", 0xe8a54b},  {"seg-2", 0x6aa9e9},     {"seg-3", 0xa58be0},
      {"seg-4", 0x7d8a98},    {"m-1", 0xe8a54b},    {"m-2", 0x6fc3ea},       {"m-3", 0x9be08b},
      {"m-4", 0xc670c0},      {"m-5", 0x7d8a98},    {"c-tokens", 0x44cffe},  {"c-sessions", 0x75d78d},
      {"c-lines", 0xc9adfc},  {"c-commits", 0xfe99ca}, {"h1", 0x35325a},     {"h2", 0x8a4e85},
      {"h3", 0xe47665},       {"h4", 0xfec675}};
  for (const auto &e : table) {
    if (key == e.key) return e.rgb;
  }
  return 0;
}

// A palette key's colour: the device's palette, else Ember dark's, else the accent's.
inline uint32_t theme_colour(const std::string &palette_json, const std::string &key) {
  uint32_t fallback = ember(key);
  return colour(palette_json, key.c_str(), fallback ? fallback : ember("accent"));
}

// The palette's colour for each of the theme's roles (theme_styles.h, style_definitions.yaml th_*):
// the usage page's background, its rules, its dim text and its text; Ember dark's for a key it lacks.
// A dark theme: its background's luminance under half (the web's "auto" finish is glow in one).
inline bool is_dark(uint32_t bg) {
  double r = (bg >> 16) & 0xff, g = (bg >> 8) & 0xff, b = bg & 0xff;
  return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0 < 0.5;
}

// The theme styles' colours. The finish (input.css data-finish="glow", which "auto" chooses in a
// dark theme): `glow` is on, the page's top tinted with the accent (`page_top`, 20% of it), a
// card edged in `edge` (38% of the accent into the line) and haloed in the accent. A chosen button
// (.on, every theme) runs from the accent to `on_end` (45% of the accent into accent-2). Mixed as
// CSS color-mix(in srgb) (spark_chart.h mix_rgb).
struct ThemeColours {
  uint32_t page, rule, dim, text, accent, accent_2, panel;
  bool glow;
  uint32_t page_top, edge, on_end;
};

inline ThemeColours theme_colours(const std::string &palette_json) {
  ThemeColours c = {theme_colour(palette_json, "bg"),     theme_colour(palette_json, "line"),
                    theme_colour(palette_json, "dim"),    theme_colour(palette_json, "text"),
                    theme_colour(palette_json, "accent"), theme_colour(palette_json, "accent-2"),
                    theme_colour(palette_json, "panel"),  false, 0, 0, 0};
  c.glow = is_dark(c.page);
  c.page_top = c.glow ? mix_rgb(c.accent, c.page, 0.20) : c.page;
  c.edge = c.glow ? mix_rgb(c.accent, c.rule, 0.38) : c.rule;
  c.on_end = mix_rgb(c.accent, c.accent_2, 0.45);
  return c;
}

// The largest count shown, as the server's MAX_COUNT: past it, or not finite, a count is unknown.
static const double MAX_COUNT = 1e15;

inline bool sane_count(double value) { return std::isfinite(value) && std::fabs(value) <= MAX_COUNT; }

// printf of one double, as Python's f-string of the same format.
inline std::string fmt(const char *format, double value) {
  char buf[48];
  snprintf(buf, sizeof(buf), format, value);
  return buf;
}

// Tokens in thousands to one place, as the web page's ktokens: 145000 -> 145.0k,
// 1234567 -> 1,234.6k.
inline std::string ktokens(double value) {
  if (!sane_count(value)) return UNKNOWN;
  return grouped(fmt("%.1f", value / 1000)) + "k";
}

// A whole count with thousands separators, as the web page's count: 1124 -> 1,124. Python's
// round() and printf's %.0f both round a tie to even.
inline std::string count(double value) {
  if (!sane_count(value)) return UNKNOWN;
  std::string s = fmt("%.0f", value);
  return grouped(s == "-0" ? "0" : s);
}

// The smallest of 1, 2, 2.5 and 5 times a power of ten that is at least `value` (0 for 0, or
// for anything not a positive finite number), as chart_view_service.nice_ceiling: a chart's top.
inline double nice_ceiling(double value) {
  if (!(value > 0) || !std::isfinite(value)) return 0.0;
  double power = std::pow(10.0, std::floor(std::log10(value)));
  for (double step : {1.0, 2.0, 2.5, 5.0, 10.0}) {
    if (step * power >= value * (1 - 1e-12)) return step * power;
  }
  return 10.0 * power;
}

// A count in at most four characters, as the web page's compact: 238077 -> 238k,
// 55534265 -> 55.5M; the unit is chosen after rounding, so 999,960 is 1.0M.
inline std::string compact(double value) {
  if (!sane_count(value)) return UNKNOWN;
  static const struct { double size; const char *suffix; } units[] = {
      {1e15, "P"}, {1e12, "T"}, {1e9, "B"}, {1e6, "M"}, {1e3, "k"}};
  for (const auto &u : units) {
    double scaled = value / u.size;
    if (std::fabs(scaled) >= 0.9995) {
      bool one_place = std::strtod(fmt("%.1f", std::fabs(scaled)).c_str(), nullptr) < 100;
      return fmt(one_place ? "%.1f" : "%.0f", scaled) + u.suffix;
    }
  }
  return fmt("%.0f", value);
}

// A formatted figure shortened for a column too narrow for it: its number compact, between the
// same prefix and suffix ("$98,765.43" -> "$98.8k", "9,900,000,000" -> "9.9B", "2750.0h" ->
// "2.8kh"). Unchanged when it is no single figure (two figures, text), already carries a unit of
// size (k, M, B, T, P), or is under 1,000; but hundreds of dollars go without their cents ("$808.38" ->
// "$808").
inline std::string compact_figure(const std::string &text) {
  size_t first = text.find_first_of("0123456789");
  if (first == std::string::npos) return text;
  size_t end = text.find_first_not_of("0123456789,.", first);
  if (end == std::string::npos) end = text.size();
  std::string prefix = text.substr(0, first), suffix = text.substr(end);
  if (suffix.find_first_of("0123456789kMBTP") != std::string::npos || prefix.find_first_of("0123456789") != std::string::npos) {
    return text;
  }
  for (char c : prefix + suffix) {
    if (std::isalpha((unsigned char)c) && suffix.find(c) == std::string::npos) return text;
  }
  std::string digits;
  for (size_t i = first; i < end; i++) {
    if (text[i] != ',') digits += text[i];
  }
  double v = std::strtod(digits.c_str(), nullptr);
  bool hundreds = v >= 100 && prefix.find('$') != std::string::npos;
  if (!(v >= 1000) && !hundreds) return text;
  return prefix + compact(v) + suffix;
}

// HEADER's footer after the four token types: " · 1.2k other" when the answer counts tokens of a type
// it does not name (its fifth figure), else nothing.
inline std::string other_tokens(const std::vector<double> &tokens) {
  return tokens.size() > 4 && sane_count(tokens[4]) && tokens[4] > 0 ? " · " + compact(tokens[4]) + " other" : "";
}

// A compact count after its sign, as the web page's signed: +1.2k, −340; unknown alone.
inline std::string signed_count(double value, const char *sign) {
  return sane_count(value) ? sign + compact(value) : UNKNOWN;
}

// Milliseconds in the largest unit that keeps them readable, as the web page's duration: 640ms,
// 6.1s, 12.4m, 1.5h; the unit is chosen after rounding, so 59,960 ms is 1.0m.
inline std::string duration(double ms) {
  if (!sane_count(ms)) return UNKNOWN;
  if (std::nearbyint(ms) < 1000) return fmt("%.0f", ms) + "ms";
  if (std::strtod(fmt("%.1f", ms / 1000).c_str(), nullptr) < 60) return fmt("%.1f", ms / 1000) + "s";
  if (std::strtod(fmt("%.1f", ms / 60000).c_str(), nullptr) < 60) return fmt("%.1f", ms / 60000) + "m";
  return fmt("%.1f", ms / 3600000) + "h";
}

// How long ago, in its largest whole unit, as the web page's age: 36s, 4m, 2h, 3d; a time ahead
// (a host clock running fast) is 0s.
inline std::string age(long long seconds) {
  if (seconds < 0) seconds = 0;
  if (seconds >= 86400) return std::to_string(seconds / 86400) + "d";
  if (seconds >= 3600) return std::to_string(seconds / 3600) + "h";
  if (seconds >= 60) return std::to_string(seconds / 60) + "m";
  return std::to_string(seconds) + "s";
}

// Seconds since the epoch of an ISO-8601 instant as the server writes it
// (2026-12-04T17:45:21.123456Z, or with +00:00 or another offset); false when it does not parse.
inline bool iso_epoch(const std::string &iso, long long *out) {
  int y, mo, d, h, mi, s;
  int used = 0;
  if (sscanf(iso.c_str(), "%4d-%2d-%2dT%2d:%2d:%2d%n", &y, &mo, &d, &h, &mi, &s, &used) != 6 ||
      used != 19)
    return false;
  if (mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || s > 60) return false;
  size_t at = 19;
  if (at < iso.size() && iso[at] == '.') {
    at++;
    while (at < iso.size() && isdigit((unsigned char)iso[at])) at++;
  }
  long long offset = 0;
  std::string zone = iso.substr(at);
  if (zone == "Z" || zone == "z") {
    offset = 0;
  } else if (zone.size() == 6 && (zone[0] == '+' || zone[0] == '-') && zone[3] == ':' &&
             isdigit((unsigned char)zone[1]) && isdigit((unsigned char)zone[2]) &&
             isdigit((unsigned char)zone[4]) && isdigit((unsigned char)zone[5])) {
    int zh = (zone[1] - '0') * 10 + (zone[2] - '0'), zm = (zone[4] - '0') * 10 + (zone[5] - '0');
    offset = (zone[0] == '-' ? -1 : 1) * (zh * 3600LL + zm * 60LL);
  } else {
    return false;  // no zone: the server writes every instant tz-aware
  }
  *out = utc_epoch(y, mo, d, h, mi, s) - offset;
  return true;
}

// The clock's form, as GET /config's time_format: true for "12h" (the default, as the server's),
// false for "24h". do_fetch_config sets it.
inline bool &clock_12h() {
  static bool twelve = true;
  return twelve;
}

inline void set_time_format(const std::string &time_format) { clock_12h() = time_format != "24h"; }

// A time of day as the web page writes it: "2:30 PM" (12h) or "14:30" (24h).
inline std::string clock_text(int hour, int minute) {
  hour = ((hour % 24) + 24) % 24;
  minute = ((minute % 60) + 60) % 60;
  char buf[12];
  if (clock_12h()) {
    snprintf(buf, sizeof(buf), "%d:%02d %s", hour % 12 == 0 ? 12 : hour % 12, minute, hour < 12 ? "AM" : "PM");
  } else {
    snprintf(buf, sizeof(buf), "%02d:%02d", hour, minute);
  }
  return buf;
}

// An hour as an axis label, as the web page's heatmap: "12a", "3p" (12h) or "00", "15" (24h).
inline std::string hour_label(int hour) {
  hour = ((hour % 24) + 24) % 24;
  char buf[8];
  if (clock_12h()) snprintf(buf, sizeof(buf), "%d%s", hour % 12 == 0 ? 12 : hour % 12, hour < 12 ? "a" : "p");
  else snprintf(buf, sizeof(buf), "%02d", hour);
  return buf;
}

// The zone's last change of offset (daylight saving), as this display saw it: GET /config names the
// offset of now alone, and an instant before the change is told in the offset it had then.
struct ZoneChange {
  std::string zone;     // the zone's name, as the last read gave it; empty before one
  int offset = 0;       // the last one read
  long long read = 0;   // ... and when
  int before = 0;       // the offset up to `at`
  long long at = 0;     // the hour the change fell on; 0: none seen
};

inline ZoneChange &zone_change() {
  static ZoneChange z;
  return z;
}

// `zone`'s offset as read at `now` (do_fetch_config). A change since a read of the same zone at most
// an hour old was made on the hour before `now`. In another zone every time is told in it.
inline void zone_read(ZoneChange &z, const std::string &zone, int offset, long long now) {
  if (zone != z.zone) {
    z.at = 0;
  } else if (offset != z.offset) {
    bool lately = !zone.empty() && now >= z.read && now - z.read <= 3600;
    z.before = z.offset;
    z.at = lately ? now - now % 3600 : 0;
  }
  z.zone = zone;
  z.offset = offset;
  z.read = now;
}

// The offset at `epoch`, when `offset_minutes` is the one of now.
inline int offset_at(long long epoch, int offset_minutes) {
  const ZoneChange &z = zone_change();
  return z.at != 0 && offset_minutes == z.offset && epoch < z.at ? z.before : offset_minutes;
}

// The local time of day of an epoch second, `offset_minutes` east of UTC (offset_at), in the
// clock's form (clock_text).
inline std::string local_hhmm_at(long long epoch, int offset_minutes) {
  offset_minutes = offset_at(epoch, offset_minutes);
  long long local = epoch + offset_minutes * 60LL;
  long long minutes = local >= 0 ? local / 60 : -((-local + 59) / 60);  // floor, before 1970 too
  long long minute_of_day = (minutes % 1440 + 1440) % 1440;
  return clock_text((int)(minute_of_day / 60), (int)(minute_of_day % 60));
}

// The local time of day of an ISO-8601 instant as the server writes it, in local time; empty when it does not
// parse (iso_epoch).
inline std::string local_hhmm(const std::string &iso, int offset_minutes) {
  long long at = 0;
  return iso_epoch(iso, &at) ? local_hhmm_at(at, offset_minutes) : "";
}

// The web page's live marker: "live 5:45 PM" (or 17:45), the read's local time; "stale …" when the
// server said its figures are stale or the last read failed. The dot before it is the top bar's own
// (chrome.h live_paint).
inline std::string live_marker(const std::string &read_at, bool stale, int offset_minutes) {
  std::string at = local_hhmm(read_at, offset_minutes);
  return std::string(stale ? "stale" : "live") + (at.empty() ? "" : " " + at);
}

// One request's dollars to a tenth of a cent, as the web page's usd_fine: $0.098, $1.204, so a
// right-aligned column lines up on the decimal point; negative only when it rounds below zero.
inline std::string usd_fine(double value) {
  if (!sane_usd(value)) return UNKNOWN;
  std::string s = fmt("%.3f", value);
  bool negative = !s.empty() && s[0] == '-';
  if (negative) s.erase(0, 1);
  if (s == "0.000") negative = false;
  return std::string(negative ? "-$" : "$") + grouped(s);
}

// A request's seconds, as the web page shows round(duration_ms / 1000, 1) through str(): 6.1,
// 12.0, 0.0; unknown as –.
inline std::string secs(double ms) {
  if (!sane_count(ms)) return UNKNOWN;
  return fmt("%.1f", ms / 1000);
}

// The host's first name: `host10.example.net` -> `host10`.
inline std::string host_short(const std::string &host) { return host.substr(0, host.find('.')); }

// Server text for a label drawn with LVGL's recolor ("#RRGGBB text#"), where a '#' starts or ends
// a colour and has no escape: each '#' shows as a space, so a name can never recolor the line.
inline std::string recolor_safe(const std::string &s) {
  std::string out = s;
  for (char &c : out) {
    if (c == '#') c = ' ';
  }
  return out;
}

// Server text on one line: each control character (a newline in a repo's or a tool's name) is a
// space, so a name can never add a line to a label.
inline std::string plain_line(const std::string &s) {
  std::string out = s;
  for (char &c : out) {
    if ((unsigned char)c < 0x20 || c == 0x7f) c = ' ';
  }
  return out;
}

// At most `bytes` bytes of `s`, ending in "…" (3 bytes) when cut, never inside a UTF-8 character.
inline std::string clip(const std::string &s, size_t bytes) {
  if (s.size() <= bytes) return s;
  // Room for the "…" (3 bytes) and at least one character before it; under that, a bare cut.
  bool ellipsis = bytes >= 4;
  size_t n = ellipsis ? bytes - 3 : bytes;
  while (n > 0 && ((unsigned char)s[n] & 0xC0) == 0x80) n--;
  return s.substr(0, n) + (ellipsis ? "…" : "");
}

// The first `chars` characters of `s` (UTF-8: a character's continuation bytes stay with it).
inline std::string first_chars(const std::string &s, size_t chars) {
  size_t i = 0, seen = 0;
  while (i < s.size() && seen < chars) {
    i++;
    while (i < s.size() && ((unsigned char)s[i] & 0xC0) == 0x80) i++;
    seen++;
  }
  return s.substr(0, i);
}

// One coloured run for a recolor label: `text` in `rgb` (0xRRGGBB).
inline std::string coloured(uint32_t rgb, const std::string &text) {
  char hex[8];
  snprintf(hex, sizeof(hex), "%06X", (unsigned)(rgb & 0xffffff));
  return std::string("#") + hex + " " + recolor_safe(text) + "#";
}

// The server's label for a missing tag (usage_schema.NONE_LABEL).
static const char *const NONE_LABEL = "(none)";

// The model without the `claude-` every one starts with: `claude-opus-5-5` -> `opus-5-5`;
// empty when no model is known.
inline std::string model_name(const std::string &model) {
  if (model.empty() || model == NONE_LABEL) return "";
  return model.compare(0, 7, "claude-") == 0 ? model.substr(7) : model;
}

// The palette index of a model's family, as the web page's model_color: opus 1, sonnet 2,
// haiku 3, fable 4, anything else 5 (grey).
inline int model_color(const std::string &model) {
  static const char *const families[] = {"opus", "sonnet", "haiku", "fable"};
  for (int i = 0; i < 4; i++) {
    if (model.find(families[i]) != std::string::npos) return i + 1;
  }
  return 5;
}

// Whether a context is at or past the fleet's warning, 85% of the 1M window, judged on the
// figure shown beside it (thousands to one place), as the web page's context_hot: 849,950
// shows as 850.0k, so it is red.
inline bool context_hot(double tokens) {
  if (!sane_count(tokens)) return false;
  return std::strtod(fmt("%.1f", tokens / 1000).c_str(), nullptr) >= 850.0;
}

}  // namespace luxtokens_ui
