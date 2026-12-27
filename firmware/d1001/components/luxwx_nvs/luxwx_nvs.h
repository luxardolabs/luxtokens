#pragma once

/**
 * luxwx_nvs — NVS wrapper for LuxWX e-ink displays.
 *
 * All data lives in NVS namespace "luxwx", separate from ESPHome internals
 * and WiFi credentials ("nvs.net80211").
 *
 * NVS keys and types:
 *
 *   Registration (set after POST /register):
 *     eink_id       string   UUID from backend
 *     api_key       string   Plaintext API key (lxe_...)
 *     claimed       u8       0 = unclaimed, 1 = claimed
 *
 *   Config (set from GET /config response after claim):
 *     station_id    string   Assigned station UUID
 *     unit_system   string   "imperial" or "metric"
 *     display_name  string   User-given name
 *     sleep_min     u32      Day sleep interval in minutes (default: 15)
 *     night_min     u32      Night sleep interval in minutes (default: 60)
 *     night_start   u8       Night start hour 0-23 (default: 22)
 *     night_end     u8       Night end hour 0-23 (default: 6)
 *
 *   WiFi state:
 *     wifi_fails    u8       Consecutive WiFi failure count (reset to 0 on connect)
 *     ap_pin        string   8-digit numeric AP password (generated once on first boot)
 *
 *   NOT in NVS:
 *     playlist, current_screen_idx — server is source of truth
 *
 * All read methods return a sensible default if the key doesn't exist
 * (empty string for strings, 0 for integers).
 *
 * erase_all() clears only the "luxwx" namespace — WiFi creds are untouched.
 */

#include <string>
#include <vector>
#include "esphome/core/component.h"

namespace luxwx_nvs {

/**
 * Initialize NVS flash. Call once at boot (safe to call multiple times).
 * Returns true on success.
 */
bool init();

/** Read a string value. Returns "" if key not found. */
std::string read_string(const char *key);

/** Write a string value. Returns true on success. */
bool write_string(const char *key, const std::string &value);

/** Read a uint8_t value. Returns 0 if key not found. */
uint8_t read_u8(const char *key);

/** Write a uint8_t value. Returns true on success. */
bool write_u8(const char *key, uint8_t value);

/** Read a uint32_t value. Returns 0 if key not found. */
uint32_t read_u32(const char *key);

/** Write a uint32_t value. Returns true on success. */
bool write_u32(const char *key, uint32_t value);

/** Check if a key exists in the "luxwx" namespace. */
bool has_key(const char *key);

/**
 * Erase all keys in the "luxwx" namespace (factory reset).
 * Does NOT touch WiFi credentials or ESPHome internals.
 * Returns true on success.
 */
bool erase_all();

/**
 * The lxkeys partition (partitions-d1001.csv): each server's id, key and claim, kept apart from
 * NVS because the install page's USB flash blanks NVS and not lxkeys. A display whose partition
 * table predates lxkeys (updated over the air) has none: reads give "" and 0, writes are lost.
 */
std::string kept_read_string(const char *key);
bool kept_write_string(const char *key, const std::string &value);
uint8_t kept_read_u8(const char *key);
bool kept_write_u8(const char *key, uint8_t value);
/** The server each slot names (its "sv_" keys, portal_input.h slot_key), in no order. */
std::vector<std::string> kept_servers();
/** Erase lxkeys (factory reset): its keys, or the whole partition when one will not go. */
bool kept_erase_all();

/// The two stores as portal_input.h's remember / recall / forget / switch_server read them.
struct Live {
  std::string str(const char *k) { return read_string(k); }
  void put_str(const char *k, const std::string &v) { write_string(k, v); }
  uint8_t u8(const char *k) { return read_u8(k); }
  void put_u8(const char *k, uint8_t v) { write_u8(k, v); }
};
struct Kept {
  std::string str(const char *k) { return kept_read_string(k); }
  void put_str(const char *k, const std::string &v) { kept_write_string(k, v); }
  uint8_t u8(const char *k) { return kept_read_u8(k); }
  void put_u8(const char *k, uint8_t v) { kept_write_u8(k, v); }
  std::vector<std::string> servers() { return kept_servers(); }
};

/// ESPHome Component wrapper — calls init() at boot.
class LuxwxNvs : public esphome::Component {
 public:
  void setup() override { init(); }
  float get_setup_priority() const override {
    return esphome::setup_priority::HARDWARE;
  }
};

}  // namespace luxwx_nvs
