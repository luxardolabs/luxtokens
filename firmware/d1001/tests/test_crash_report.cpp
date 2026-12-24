// crash_report.h: the last crash's lines kept from the log, sent in telemetry until the server says
// it stored them. Run with `make unit`.
#include <ArduinoJson.h>

#include <cstdio>
#include <string>

#include "../common/d1001/crash_report.h"

using namespace luxtokens_ui;

static int failures = 0;

#define EXPECT(cond, what)            \
  do {                                \
    if (!(cond)) {                    \
      std::printf("FAIL %s\n", what); \
      failures++;                     \
    }                                 \
  } while (0)

int main() {
  // Kept only while capturing, and only the crash handler's tag.
  {
    CrashReport r;
    r.keep("esp32.crash", "*** CRASH DETECTED ON PREVIOUS BOOT ***");
    EXPECT(!r.pending(), "nothing kept outside the boot's replay");
    r.capturing = true;
    r.keep("rotation", "screen 13: paint 3 ms");
    EXPECT(!r.pending(), "another tag's line is not the crash's");
    r.keep("esp32.crash", "*** CRASH DETECTED ON PREVIOUS BOOT ***");
    r.keep("esp32.crash", "  Reason: Fault");
    r.keep(nullptr, "x");
    r.keep("esp32.crash", nullptr);
    EXPECT(r.lines.size() == 2 && r.lines[1] == "  Reason: Fault", "the crash's lines, in order");
  }

  // A line's colour codes, control characters and trailing space dropped; cut at the limit.
  {
    CrashReport r;
    r.capturing = true;
    r.keep("esp32.crash", "\x1b[1;31m  pc: 0x4FF002C0\x1b[0m  \r\n");
    EXPECT(r.lines.size() == 1 && r.lines[0] == "  pc: 0x4FF002C0", "colours, CR/LF and trailing space dropped");
    r.keep("esp32.crash", "Reason: Fault \xc3\xa9\xe2\x80\x94 core 1");
    EXPECT(r.lines.back() == "Reason: Fault  core 1", "only ASCII kept: a cut never splits a character");
    r.lines.pop_back();
    r.keep("esp32.crash", "\x1b[0m");
    EXPECT(r.lines.size() == 1, "a line that is only a colour code is not kept");
    r.keep("esp32.crash", std::string(500, 'a').c_str());
    EXPECT(r.lines.back().size() == CRASH_LINE_MAX, "a long line cut at CRASH_LINE_MAX");
    for (int i = 0; i < 100; i++) r.keep("esp32.crash", "bt: 0x4FF002B0");
    EXPECT(r.lines.size() == CRASH_LINES_MAX, "at most CRASH_LINES_MAX lines");
  }

  // The reset reason by esp_reset_reason()'s value, in ESP-IDF's order.
  EXPECT(std::string(reset_reason_name(1)) == "power_on" && std::string(reset_reason_name(3)) == "software" &&
             std::string(reset_reason_name(4)) == "panic" && std::string(reset_reason_name(6)) == "task_watchdog" &&
             std::string(reset_reason_name(9)) == "brownout" && std::string(reset_reason_name(15)) == "cpu_lockup",
         "each reason's name");
  EXPECT(std::string(reset_reason_name(0)) == "unknown" && std::string(reset_reason_name(16)) == "unknown" &&
             std::string(reset_reason_name(-1)) == "unknown",
         "anything else is unknown");

  // The report's fields: the reason always, the crash while one is held, both valid JSON.
  {
    CrashReport r;
    EXPECT(crash_json(r, 1) == "\"reset_reason\":\"power_on\",", "no crash: the reason alone");
    r.capturing = true;
    r.keep("esp32.crash", "Reason: \"Fault\" \\ core 1");
    r.keep("esp32.crash", "pc: 0x4FF002C0");
    const std::string body = "{" + crash_json(r, 4) + "\"x\":1}";
    JsonDocument doc;
    EXPECT(deserializeJson(doc, body) == DeserializationError::Ok, "the body parses");
    EXPECT(std::string(doc["reset_reason"] | "") == "panic", "the reason");
    EXPECT(doc["crash"]["lines"].size() == 2, "every line");
    EXPECT(std::string(doc["crash"]["lines"][0] | "") == "Reason: \"Fault\" \\ core 1", "quotes and backslashes kept");
  }

  // The server's answer: stored only when it says so, as a true boolean in its data.
  EXPECT(crash_stored("{\"data\":{\"status\":\"ok\",\"crash_stored\":true}}"), "stored");
  EXPECT(!crash_stored("{\"data\":{\"status\":\"ok\"}}"), "an answer without it: not stored");
  EXPECT(!crash_stored("{\"data\":{\"crash_stored\":false}}"), "false: not stored");
  EXPECT(!crash_stored("{\"data\":{\"crash_stored\":\"true\"}}"), "a string: not stored");
  EXPECT(!crash_stored("{\"crash_stored\":true}"), "outside data: not stored");
  EXPECT(!crash_stored("not json") && !crash_stored(""), "a body that is not JSON: not stored");

  if (failures) {
    std::printf("test_crash_report: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("crash_report: all passed\n");
  return 0;
}
