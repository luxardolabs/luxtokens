// The display's last crash and why it last restarted, for telemetry (docs/API.md, "reset_reason"
// and "crash"). ESPHome's crash handler keeps the last crash in memory that survives a restart and
// logs it at boot under the "esp32.crash" tag; it clears it only when a log client takes it, and a
// published display has none, so the display captures those lines (the logger's on_message,
// base-d1001.yaml), sends them with every report until the server answers that it stored them
// (crash_stored), and then clears the record. Checked by tests/test_crash_report.cpp.
#pragma once

#include <ArduinoJson.h>

#include <cstddef>
#include <cstring>
#include <string>
#include <vector>

#include "usage_format.h"

namespace luxtokens_ui {

// At most this many lines of a crash, each at most this long: a record is ~20 lines of 60.
static const size_t CRASH_LINES_MAX = 32;
static const size_t CRASH_LINE_MAX = 160;
static const char *const CRASH_LOG_TAG = "esp32.crash";

struct CrashReport {
  std::vector<std::string> lines;
  bool capturing = false;  // while the boot replays the crash handler's lines into the log

  // A log line kept when it is one of the crash's (its tag, while capturing): its colour codes,
  // anything but printable ASCII and its trailing space dropped, cut at CRASH_LINE_MAX, at most CRASH_LINES_MAX lines.
  void keep(const char *tag, const char *message) {
    if (!capturing || tag == nullptr || message == nullptr || std::strcmp(tag, CRASH_LOG_TAG) != 0) return;
    if (lines.size() >= CRASH_LINES_MAX) return;
    std::string out;
    for (const char *p = message; *p != '\0'; p++) {
      if (*p == '\x1b') {  // an ANSI colour code: ESC [ ... letter
        while (*p != '\0' && !((*p >= 'A' && *p <= 'Z') || (*p >= 'a' && *p <= 'z'))) p++;
        if (*p == '\0') break;
        continue;
      }
      if ((unsigned char)*p < 0x20 || (unsigned char)*p > 0x7e) continue;  // ASCII only: a cut never splits a character
      out += *p;
    }
    while (!out.empty() && out.back() == ' ') out.pop_back();
    if (out.size() > CRASH_LINE_MAX) out.resize(CRASH_LINE_MAX);
    if (!out.empty()) lines.push_back(out);
  }

  bool pending() const { return !lines.empty(); }
};

inline CrashReport &crash_report() {
  static CrashReport r;
  return r;
}

// esp_reset_reason()'s value (ESP-IDF esp_system.h, in its order) as telemetry's reset_reason.
inline const char *reset_reason_name(int reason) {
  static const char *const NAMES[] = {"unknown",  "power_on",  "external",       "software",
                                      "panic",    "interrupt_watchdog", "task_watchdog", "other_watchdog",
                                      "deep_sleep", "brownout", "sdio",          "usb",
                                      "jtag",     "efuse",     "power_glitch",   "cpu_lockup"};
  if (reason < 0 || (size_t)reason >= sizeof(NAMES) / sizeof(NAMES[0])) return "unknown";
  return NAMES[reason];
}

// The report's fields: "reset_reason":"...", and "crash":{"lines":[...]} while one is held; each
// followed by a comma, as the telemetry body is built.
inline std::string crash_json(const CrashReport &r, int reset_reason) {
  std::string out = "\"reset_reason\":\"" + std::string(reset_reason_name(reset_reason)) + "\",";
  if (!r.pending()) return out;
  out += "\"crash\":{\"lines\":[";
  for (size_t i = 0; i < r.lines.size(); i++) {
    if (i > 0) out += ",";
    out += "\"" + json_escape(r.lines[i]) + "\"";
  }
  return out + "]},";
}

// Whether the server's answer to a report says it stored the crash ({"data":{"crash_stored":true}}).
inline bool crash_stored(const std::string &body) {
  JsonDocument doc;
  if (deserializeJson(doc, body) != DeserializationError::Ok) return false;
  JsonVariant stored = doc["data"]["crash_stored"];
  return stored.is<bool>() && stored.as<bool>();
}

}  // namespace luxtokens_ui
