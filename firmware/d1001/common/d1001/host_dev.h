// The simulator's dev data (d1001-host.yaml `-s host_data dev`, `make dev-check`): each page drawn
// from dev's real answers, as `make dev-answers` saved them (builds/dev-answers/<name>.json,
// tooling/dev_display.py names them), each read by the device's own parser (answers.h). An answer
// missing or unreadable logs an error, which fails the snapshot (Makefile host-snapshot).
// Simulator only: d1001-host.yaml includes it, the device build does not.
#pragma once

#include <fstream>
#include <iterator>
#include <string>

#include "answers.h"
#include "esphome/core/log.h"

namespace luxtokens_ui {

static const char *const DEV_ANSWERS_DIR = "builds/dev-answers/";

// Runs `parse` on the saved answer `name`; false, with an error logged, when it is missing, is not
// JSON or the parser refuses it.
template <typename Parse> inline bool host_dev_read(const std::string &name, Parse parse) {
  std::ifstream file(DEV_ANSWERS_DIR + name + ".json");
  if (!file) {
    ESP_LOGE("dev", "no saved answer %s (run make dev-answers)", name.c_str());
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
