// The simulator's saved answers (d1001-host.yaml `-s host_data`): each page drawn from a server's
// answers, each read by the device's own parser (answers.h): the sample ones, on made-up usage
// (sample/<name>.json, `make docs-pictures` at the repo's root), or dev's real ones, as
// `make dev-answers` saved them (builds/dev-answers/). tooling/dev_display.py names them. An
// answer missing or unreadable logs an error, which fails the snapshot (Makefile host-snapshot).
// Simulator only: d1001-host.yaml includes it, the device build does not.
#pragma once

#include <fstream>
#include <iterator>
#include <string>

#include "answers.h"
#include "esphome/core/log.h"

namespace luxtokens_ui {

// Where the answers are, set on boot from host_data; empty: the pages keep the formulas' fixture.
inline std::string &host_answers() {
  static std::string dir;
  return dir;
}

// Runs `parse` on the saved answer `name`; false, with an error logged, when it is missing, is not
// JSON or the parser refuses it.
template <typename Parse> inline bool host_dev_read(const std::string &name, Parse parse) {
  std::ifstream file(host_answers() + name + ".json");
  if (!file) {
    ESP_LOGE("dev", "no saved answer %s%s.json", host_answers().c_str(), name.c_str());
    return false;
  }
  std::string body((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>());
  JsonDocument doc;
  if (deserializeJson(doc, body)) {
    ESP_LOGE("dev", "answer %s is not JSON", name.c_str());
    return false;
  }
  if (!parse(doc.as<JsonObject>())) {
    ESP_LOGE("dev", "the parser refused answer %s", name.c_str());
    return false;
  }
  ESP_LOGI("dev", "drew answer %s", name.c_str());
  return true;
}

}  // namespace luxtokens_ui
