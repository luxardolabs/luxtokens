// The settings version (docs/API.md "Usage reads"): /config's data.config_version names the
// settings it answers (playlist, theme, brightness, clock, name, status), and every /usage/*
// answer's data.config_version names the server's now. When a usage answer names another, the
// display reads /config at once (config_refresh, base-d1001.yaml), so a changed setting reaches it
// at its next data read rather than its next config_seconds. A firmware build offered is not part
// of it: that still comes with the config cycle. Plain C++, checked by tests/test_config_version.cpp.
#pragma once

#include <cctype>
#include <string>

namespace luxtokens_ui {

// A version as the API sends it: 16 hex characters. Anything else is no version.
inline bool valid_config_version(const std::string &v) {
  if (v.size() != 16) return false;
  for (unsigned char c : v) {
    if (!std::isxdigit(c)) return false;
  }
  return true;
}

struct ConfigVersion {
  std::string held;   // the version of the settings the display holds, from its last /config
  std::string asked;  // the version a usage answer named that /config was read for
};

inline ConfigVersion &config_version_state() {
  static ConfigVersion s;
  return s;
}

// A /config answer: its version is the one the display now holds. An answer without one (an older
// server) keeps what is held.
inline void hold_config_version(const std::string &v) {
  if (!valid_config_version(v)) return;
  ConfigVersion &s = config_version_state();
  s.held = v;
  s.asked.clear();
}

// A usage answer naming `seen`: true when /config should be read now, once per version (a /config
// read that fails is not asked again on every usage read). Before the first /config nothing is
// held, and the cycle reads it anyway.
inline bool config_version_changed(const std::string &seen) {
  ConfigVersion &s = config_version_state();
  if (!valid_config_version(seen) || s.held.empty() || seen == s.held || seen == s.asked) return false;
  s.asked = seen;
  return true;
}

}  // namespace luxtokens_ui
