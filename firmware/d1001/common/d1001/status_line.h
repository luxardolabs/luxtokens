// D1001 status line: what the firmware tells the user about its errors.
//
// Every error the state machine logs (the `log_error` script in
// base-d1001.yaml) is also recorded here. The 1s `refresh_chrome` script
// reads it to draw the status pill in the active page's footer (the weather
// page's header), and the error-history popup lists the last
// HISTORY_MAX entries.
//
// A line is one of two kinds:
//   "Retrying: <cause>"      amber: the firmware retries on its own
//   "Needs action: <cause>"  red: it will not recover by retrying
// A step that later succeeds calls resolve(code), which clears the line
// when it is still showing that step's error. History is kept.
//
// Plain C++ with no ESPHome or ESP-IDF types, so the host simulator
// (eink-d1001-host-lvgl.yaml) runs the same code as the device.
#pragma once
#include <cstdlib>
#include <deque>
#include <string>

namespace luxwx_status {

static const size_t HISTORY_MAX = 10;

// The step an error code belongs to, in the words the footer uses.
inline std::string step_name(const std::string &code) {
  if (code == "register_failed") return "registration";
  if (code == "config_fetch_failed") return "settings";
  if (code == "settings_save_failed") return "saving settings";
  if (code == "usage_fetch_failed") return "usage";
  if (code == "device_disabled") return "disabled";
  if (code.compare(0, 4, "ota_") == 0 || code == "firmware_download_failed")
    return "update";
  return code;
}

// The HTTP status in a detail of the form "HTTP <n>", else 0.
inline int http_status(const std::string &detail) {
  if (detail.compare(0, 5, "HTTP ") != 0) return 0;
  return std::atoi(detail.c_str() + 5);
}

// Why it failed, short enough for the one-line footer pill.
inline std::string reason(const std::string &code, const std::string &detail) {
  if (code == "ota_low_battery") return "battery low " + detail;
  if (code == "ota_md5_mismatch") return "corrupt download";
  if (detail == "connection error") return "no connection";
  if (detail == "dns error") return "DNS lookup failed";
  return detail;  // "HTTP <n>": the Retrying / Needs action lead says which kind
}

// True when retrying cannot fix it: the server refused the request (4xx),
// the device must be plugged in before it updates, or the offered update was rolled back and only
// another build is taken. A 408 (timed out) and
// a 429 (rate limited, docs/API.md) pass on the next cycle, so they retry.
inline bool needs_action(const std::string &code, const std::string &detail) {
  if (code == "ota_low_battery" || code == "ota_rolled_back" || code == "device_disabled") return true;
  int status = http_status(detail);
  if (status == 408 || status == 429) return false;
  return status >= 400 && status < 500;
}

inline std::string cause(const std::string &code, const std::string &detail) {
  std::string why = reason(code, detail);
  std::string step = step_name(code);
  return why.empty() ? step : step + " (" + why + ")";
}

inline std::string line(const std::string &code, const std::string &detail) {
  return (needs_action(code, detail) ? "Needs action: " : "Retrying: ") +
         cause(code, detail);
}

// The line as the footer's pill shows it: at most 396 px of its font (web_top.yaml), so what matters
// is never cut (tests/test_status_line_fits.py). The history keeps the whole line. A message an admin
// or the setup words (device_disabled, no_server) is as long as it is, and ends in "...".
inline std::string pill(const std::string &code, const std::string &detail) {
  if (code == "ota_paused") {  // "..., next try at 9:21 PM"
    size_t at = detail.rfind("at ");
    return "Retrying: update" + (at == std::string::npos ? "" : " " + detail.substr(at));
  }
  if (code == "firmware_download_failed") return "Retrying: update (failed)";
  if (code == "ota_md5_mismatch") return "Retrying: update (corrupt)";
  if (code == "ota_low_battery") return "Needs action: plug in to update";
  if (code == "ota_rolled_back") return "Needs action: update failed";
  if (code == "ota_refused") return "Retrying: update (refused)";
  if (code == "ota_radio_failed") return "Retrying: WiFi radio update";
  if (code == "device_disabled" || code == "no_server") return line(code, detail);
  std::string why = reason(code, detail);
  if (why == "no connection" || why == "DNS lookup failed") why = "offline";
  else if (why == "unreadable answer") why = "bad answer";
  const bool action = needs_action(code, detail);
  if (action && http_status(why) > 0) why = why.substr(5);  // "404"
  const std::string step = code == "register_failed"        ? "sign-up"
                           : code == "settings_save_failed" ? "saving"
                                                            : step_name(code);
  return (action ? "Needs action: " : "Retrying: ") + step + (why.empty() ? "" : " (" + why + ")");
}

struct State {
  std::string code;   // the error the footer shows; empty when none
  std::string text;   // its line there (pill)
  bool action = false;
  std::deque<std::string> history;  // newest first, "<when>  <line>"
  unsigned version = 0;  // bumped on every change, so the screen redraws once
};

inline State &state() {
  static State s;
  return s;
}

// Record an error. `when` is the local time it happened ("" when the clock
// is not set yet).
inline void record(const std::string &code, const std::string &detail,
                   const std::string &when) {
  State &s = state();
  s.code = code;
  s.text = pill(code, detail);
  s.action = needs_action(code, detail);
  const std::string whole = line(code, detail);
  s.history.push_front(when.empty() ? whole : when + "  " + whole);
  while (s.history.size() > HISTORY_MAX) s.history.pop_back();
  s.version++;
}

// Show an error already recorded again, when the footer shows none: one that still stands after another
// step's error took its place and cleared. The history keeps its one entry.
inline void show_again(const std::string &code, const std::string &detail) {
  State &s = state();
  if (!s.code.empty()) return;
  s.code = code;
  s.text = pill(code, detail);
  s.action = needs_action(code, detail);
  s.version++;
}

// The step `code` succeeded: clear the footer if it shows that step's error.
inline void resolve(const std::string &code) {
  State &s = state();
  if (s.code != code) return;
  s.code.clear();
  s.text.clear();
  s.action = false;
  s.version++;
}

inline std::string history_text() {
  const State &s = state();
  if (s.history.empty()) return "No errors since the display started.";
  std::string out;
  for (const auto &entry : s.history) {
    if (!out.empty()) out += "\n";
    out += entry;
  }
  return out;
}

// Footer glyphs, on the same thresholds as the e-ink status icons.
inline const char *wifi_glyph(float rssi) {
  return (rssi >= -50.0f) ? "\U000F0928" :
         (rssi >= -60.0f) ? "\U000F0925" :
         (rssi >= -67.0f) ? "\U000F0922" :
         (rssi >= -70.0f) ? "\U000F091F" :
                            "\U000F092B";
}

// D1001 cell thresholds, from the Seeed BSP's 21-point table (the e-ink curve does not fit this
// cell).
inline const char *battery_glyph(float volts) {
  return (volts >= 3.97f) ? "\U000F0079" :
         (volts >= 3.83f) ? "\U000F0081" :
         (volts >= 3.72f) ? "\U000F007F" :
         (volts >= 3.63f) ? "\U000F007D" :
         (volts >= 3.42f) ? "\U000F007B" :
                            "\U000F10CD";
}

}  // namespace luxwx_status
