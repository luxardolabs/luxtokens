// No log statement in the firmware prints a WiFi password: the USB log shows every argument in
// full (ESPHome's LOG_SECRET hides one only in its dashboard). Reads the sources and fails on any
// ESP_LOG* call whose arguments name the password a person typed (`psk`, the portal's variable,
// `wifi_test_new_psk`, the WiFi popup's) or the setup PIN, which opens the setup access point. Run with `make unit`, from firmware/d1001.
#include <cstdio>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

static int failures = 0;

static std::string read(const std::string &path) {
  std::ifstream f(path);
  std::stringstream s;
  s << f.rdbuf();
  return s.str();
}

// Every ESP_LOG*( ... ); call in `text`, as written (up to its closing ");").
static std::vector<std::string> log_calls(const std::string &text) {
  std::vector<std::string> out;
  size_t at = 0;
  while ((at = text.find("ESP_LOG", at)) != std::string::npos) {
    size_t end = text.find(");", at);
    if (end == std::string::npos) break;
    out.push_back(text.substr(at, end - at + 2));
    at = end;
  }
  return out;
}

static void check(const std::string &path) {
  std::string text = read(path);
  if (text.empty()) {
    std::printf("FAIL %s: could not read it\n", path.c_str());
    failures++;
    return;
  }
  for (const std::string &call : log_calls(text)) {
    for (const char *secret : {"psk.c_str()", "psk)", "wifi_test_new_psk", "password.c_str()", "pin.c_str()", "? pin :", "ap_pin"}) {
      if (call.find(secret) != std::string::npos) {
        std::printf("FAIL %s logs a password (%s): %s\n", path.c_str(), secret, call.substr(0, 120).c_str());
        failures++;
      }
    }
  }
}

int main() {
  for (const char *path : {"components/luxwx_captive_portal/captive_portal.cpp",
                           "components/luxwx_captive_portal/portal_input.h", "common/base-d1001.yaml",
                           "common/d1001/modal_wifi.yaml", "d1001.yaml"}) {
    check(path);
  }
  // ESPHome's wifi logs the access point's password below INFO, improv_serial the network's at DEBUG.
  std::string base = read("common/base-d1001.yaml");
  size_t logs = base.find("\n  logs:\n"), end = base.find("on_message:", logs);
  for (const char *quiet : {"\n    wifi: INFO\n", "\n    improv_serial: INFO\n"}) {
    if (logs == std::string::npos || base.substr(logs, end - logs).find(quiet) == std::string::npos) {
      std::printf("FAIL logger: logs: has no%s", quiet);
      failures++;
    }
  }
  // The check finds what it looks for: a made-up call that logs one is caught.
  size_t before = failures;
  std::vector<std::string> sample = log_calls("ESP_LOGI(TAG, \"pw %s\", psk.c_str());");
  if (sample.size() != 1 || sample[0].find("psk.c_str()") == std::string::npos) {
    std::printf("FAIL the check does not see a log call\n");
    failures++;
  }
  (void)before;
  if (failures) {
    std::printf("test_no_secret_logs: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("no_secret_logs: all passed\n");
  return 0;
}
