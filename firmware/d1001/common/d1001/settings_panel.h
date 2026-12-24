// The display panel the top bar's gear opens (modal_settings.yaml): this display's brightness and
// theme, changed on the display and saved to the server (docs/API.md, PATCH
// /api/v1/devices/{id}/settings), and the way to the WiFi and recent-errors pop-ups. Plain C++
// with ArduinoJson, so tests/test_settings_panel.cpp runs it on the build machine.
#pragma once

#include <ArduinoJson.h>

#include <string>
#include <vector>

#include "rotation.h"
#include "usage_format.h"

namespace luxtokens_ui {

// The panel's packs at most (the web page has 15), so a long list cannot outgrow the dropdown.
static const size_t PACKS_MAX = 32;
// The slider's range: 0 is off (rotation.h brightness_at). While it is dragged the backlight follows
// it no lower than PREVIEW_MIN, so the panel stays readable; let go at 0, the screen goes dark.
static const int LEVEL_MIN = 0;
static const int LEVEL_MAX = 100;
static const int PREVIEW_MIN = 5;

// What GET /config says about this display's look: its brightness schedule and what the night hours
// do (night_mode), its pack and scheme, the packs it may pick from, and its zone's offset (minutes
// east of UTC) for the night hours. And
// whether the panel last found the night hours on (settings_fill), so the slider sets their level.
struct DisplaySettings {
  int day = 0;
  int night = 0;
  int night_start = 0;
  int night_end = 0;
  int tz_offset = 0;
  NightMode night_mode = NightMode::Dim;
  std::string pack;
  std::string scheme;
  std::vector<std::string> packs;
  bool night_now = false;
  // A level set on the slider and sent, until the next settings read says what the server holds: a
  // save that failed is sent again by a tap at the same level.
  bool level_sent = false;
};

inline DisplaySettings &display_settings() {
  static DisplaySettings s;
  return s;
}

inline int held_level(int level) { return level < LEVEL_MIN ? LEVEL_MIN : level > LEVEL_MAX ? LEVEL_MAX : level; }

// Whether the slider let go at `level` has something to save, its hours' level being `kept`.
inline bool level_to_save(const DisplaySettings &s, int level, int kept) {
  return s.level_sent || held_level(level) != held_level(kept);
}

// The backlight while the slider is dragged: the level, but never dark.
inline int preview_level(int level) { return held_level(level) < PREVIEW_MIN ? PREVIEW_MIN : held_level(level); }

// A level as the panel writes it: "60%", or "off" for 0.
inline std::string level_text(int level) {
  int l = held_level(level);
  return l == 0 ? std::string("off") : std::to_string(l) + "%";
}

inline int config_level(JsonVariantConst v) {
  if (!v.is<int>()) return 0;
  int n = v.as<int>();
  return n < 0 ? 0 : n > 100 ? 100 : n;
}

inline int config_hour(JsonVariantConst v) {
  if (!v.is<int>()) return 0;
  int n = v.as<int>();
  return n < 0 || n > 23 ? 0 : n;
}

// Reads the config answer's `data` (brightness, night_mode, theme, theme_packs,
// timezone_offset_minutes) into `out`. A field missing or of
// another type leaves its default; a pack that is not text is skipped. False when `root` is not an
// object.
inline bool parse_display_settings(JsonObjectConst root, DisplaySettings &out) {
  if (root.isNull()) return false;
  DisplaySettings s;
  JsonObjectConst bright = root["brightness"];
  if (!bright.isNull()) {
    s.day = config_level(bright["day"]);
    s.night = config_level(bright["night"]);
    s.night_start = config_hour(bright["night_start_hour"]);
    s.night_end = config_hour(bright["night_end_hour"]);
  }
  s.night_mode = night_mode_from(root["night_mode"].is<const char *>() ? root["night_mode"].as<std::string>() : "");
  // A zone is at most 14 hours from UTC.
  if (root["timezone_offset_minutes"].is<int>()) {
    int off = root["timezone_offset_minutes"].as<int>();
    s.tz_offset = off < -840 || off > 840 ? 0 : off;
  }
  JsonObjectConst theme = root["theme"];
  if (!theme.isNull()) {
    if (theme["pack"].is<const char *>()) s.pack = theme["pack"].as<const char *>();
    if (theme["scheme"].is<const char *>()) s.scheme = theme["scheme"].as<const char *>();
  }
  for (JsonVariantConst p : root["theme_packs"].as<JsonArrayConst>()) {
    if (s.packs.size() >= PACKS_MAX) break;
    if (!p.is<const char *>()) continue;
    std::string name = p.as<const char *>();
    if (name.empty() || name.find('\n') != std::string::npos) continue;
    s.packs.push_back(name);
  }
  // The display's own pack stays pickable when the list leaves it out.
  if (!s.pack.empty()) {
    bool listed = false;
    for (const std::string &p : s.packs) listed = listed || p == s.pack;
    if (!listed) s.packs.insert(s.packs.begin(), s.pack);
  }
  out = s;
  return true;
}

// A pack's name as Admin shows it: "ember" → "Ember".
inline std::string pack_label(const std::string &pack) {
  std::string s = pack;
  if (!s.empty() && s[0] >= 'a' && s[0] <= 'z') s[0] = (char)(s[0] - 'a' + 'A');
  return s;
}

// The dropdown's options, one pack a line.
inline std::string pack_options(const std::vector<std::string> &packs) {
  std::string out;
  for (const std::string &p : packs) {
    if (!out.empty()) out += "\n";
    out += pack_label(p);
  }
  return out;
}

// The index of `pack` in `packs`, or 0.
inline size_t pack_index(const std::vector<std::string> &packs, const std::string &pack) {
  for (size_t i = 0; i < packs.size(); i++) {
    if (packs[i] == pack) return i;
  }
  return 0;
}

// What the night hours show, as the schedule line says it: their level ("20%", "off"), "off" when
// night_mode darkens them, or the clock at their level.
inline std::string night_text(const DisplaySettings &s) {
  switch (s.night_mode) {
    case NightMode::Off: return "off";
    case NightMode::Clock: return "the clock at " + level_text(s.night);
    case NightMode::RedClock: return "the red clock at " + level_text(s.night);
    case NightMode::Dim: break;
  }
  return level_text(s.night);
}

// The schedule, as a line under the slider: "Day 60% · night 20% from 10p to 7a" (the clock's form,
// usage_format.h hour_label), "Day 60% · night off from 10p to 7a", or "60% all day" when there are
// no night hours.
inline std::string schedule_text(const DisplaySettings &s) {
  std::string out;
  if (s.night_start == s.night_end) {
    out = level_text(s.day) + " all day";
    if (out[0] == 'o') out[0] = 'O';
    return out;
  }
  return "Day " + level_text(s.day) + " \xC2\xB7 night " + night_text(s) + " from " + hour_label(s.night_start) + " to " +
         hour_label(s.night_end);
}

// The local hour (0-23) of an epoch second, `offset_minutes` east of UTC.
inline int local_hour(long long epoch, int offset_minutes) {
  long long local = epoch + offset_minutes * 60LL;
  return (int)(((local / 3600) % 24 + 24) % 24);
}

// Whether the night hours are on now, by the clock (`have_time` false: no clock yet, so day). The
// slider's level goes to these hours when it is let go, worked out then, not when the panel opened,
// so a level set just after the hours change goes to the hours it was set in.
inline bool night_now(bool have_time, long long epoch, const DisplaySettings &s) {
  return have_time && night_at(local_hour(epoch, s.tz_offset), s.night_start, s.night_end);
}

// Whether the display has read its settings since it started (the config names its pack). Until it
// has, the panel's brightness and theme are not this display's, and it changes neither.
inline bool settings_known(const DisplaySettings &s) { return !s.pack.empty(); }

// What the slider sets: the night level in the night hours, else the day level.
inline const char *slider_caption(bool night) { return night ? "BRIGHTNESS AT NIGHT" : "BRIGHTNESS BY DAY"; }

// The save's body: only the level the slider changed, held to the slider's range.
inline std::string brightness_body(bool night, int level) {
  JsonDocument doc;
  doc["brightness"][night ? "night" : "day"] = held_level(level);
  std::string out;
  serializeJson(doc, out);
  return out;
}

// The save's body for a theme: the pack and the scheme ("dark" or "light").
inline std::string theme_body(const std::string &pack, const std::string &scheme) {
  JsonDocument doc;
  doc["theme"]["pack"] = pack;
  doc["theme"]["scheme"] = scheme == "light" ? "light" : "dark";
  std::string out;
  serializeJson(doc, out);
  return out;
}

// The panel's line after a save: what the server's answer means for the person at the display.
inline std::string save_result(int status) {
  if (status == 200) return "Saved.";
  // 0: no connection; below 0: the connection timed out or broke (ESPHome's http_request).
  if (status <= 0) return "Not saved: no answer from the server.";
  if (status == 409) return "Not saved: this display is not turned on in Admin.";
  if (status == 422) return "Not saved: the server would not take that value.";
  char buf[96];
  snprintf(buf, sizeof(buf), "Not saved: the server answered %d.", status);
  return buf;
}

}  // namespace luxtokens_ui
