// What do_fetch_config makes of a 200 /config answer that is no config (an error page, a cut or empty
// body): the footer says so and the cycle does not count as answered. The answer's own callback, cut from
// common/base-d1001.yaml by run.sh without the fields it reads, over the real status line.
#include <cstdio>
#include <functional>
#include <string>

#include <ArduinoJson.h>

#include "common/d1001/status_line.h"
#include "common/d1001/usage_worker.h"

#define id(x) x
#define ESP_LOGE(...) do {} while (0)
#define ESP_LOGW(...) do {} while (0)
#define ESP_LOGI(...) do {} while (0)
struct LogError { void execute(const std::string &c, const std::string &d) { luxwx_status::record(c, d, ""); } } log_error;
static std::string api_base = "https://srv.example";
static bool cycle_config_ok = false;
namespace luxwx_nvs { struct Kept {}; static void write_string(const char *, const std::string &) {} static void write_u8(const char *, int) {} }
namespace luxtokens_portal { static void forget(luxwx_nvs::Kept &, const std::string &) {} }
static void esp_restart() {}
namespace json {
static bool parse_json(const std::string &b, const std::function<bool(JsonObject)> &f) {
  JsonDocument d;
  if (deserializeJson(d, b) || d.isNull()) return false;
  return f(d.as<JsonObject>());
}
}  // namespace json
static auto on_answer =
#include "answer.inc"
;

static int failures = 0;
static void body(const char *name, const std::string &text, bool config) {
  luxwx_status::state() = {};
  luxwx_status::record("config_fetch_failed", "HTTP 503", "");
  cycle_config_ok = false;
  luxtokens_net::UsageResult res;
  res.status = 200;
  if (text.size() <= 8192) res.body = text;  // usage_worker.h: past the limit, the status alone
  on_answer(res);
  std::string want = config ? "" : "Retrying: settings (bad answer)";
  if (cycle_config_ok != config || luxwx_status::state().text != want) {
    std::printf("FAIL %s: taken %d, footer '%s'\n", name, cycle_config_ok, luxwx_status::state().text.c_str());
    failures++;
  }
}

// A change the panel could not save is told until the settings are read again, whatever that read says of it.
static void unsaved() {
  luxwx_status::state() = {};
  luxwx_status::record("settings_save_failed", "connection error", "");
  const std::string before = luxwx_status::state().text;
  luxtokens_net::UsageResult res;
  res.status = 200;
  res.body = R"({"data":{"status":"active"}})";
  on_answer(res);
  if (before != "Not saved: settings (offline)" || !luxwx_status::state().text.empty()) {
    std::printf("FAIL a failed save: '%s', after the next settings read '%s'\n", before.c_str(), luxwx_status::state().text.c_str());
    failures++;
  }
}

int main() {
  unsaved();
  body("a config", R"({"data":{"status":"active"}})", true);
  body("an error page", "<html>upgrading</html>", false);
  body("no body", "", false);
  body("past 8192 bytes", std::string(9000, ' '), false);
  body("cut JSON", R"({"data":{"status":)", false);
  body("JSON with no data", R"({"error":"x"})", false);
  if (failures) {
    std::printf("config_answer: %d failed\n", failures);
    return 1;
  }
  std::printf("config_answer: all passed\n");
  return 0;
}
