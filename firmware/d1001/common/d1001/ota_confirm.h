// Confirming an update (app rollback, d1001.yaml): an updated image boots pending, and base-d1001.yaml
// marks it valid at the end of its first config cycle that reached the server (ota_confirm_now). An
// image that has not done so within OTA_CONFIRM_LIMIT_MS of booting (no WiFi, no server, or every
// read failing) is restarted while still pending, so the bootloader boots the previous image again.
// That image takes the same build once more, since an outage looks the same as a build that cannot
// reach the server (ota_try_again: the build decides as it restarts, so the image it goes back to
// need not know the rule), and refuses it after that, or at once when it crashed (ota_offer_refused). safe_mode's
// own confirmation waits longer (SAFE_MODE_GOOD_AFTER_MS, d1001.yaml's boot_is_good_after) and never
// confirms on a shutdown, so the cycle is what confirms an update. The WiFi radio's firmware is
// written only once the running image is settled (radio_update_now). Checked by
// tests/test_ota_confirm.cpp.
#pragma once

#include <cstdint>
#include <cstdio>
#include <string>

namespace luxtokens_ui {

static const uint32_t OTA_CONFIRM_LIMIT_MS = 10u * 60u * 1000u;
// d1001.yaml safe_mode: boot_is_good_after (15min): kept above the limit.
static const uint32_t SAFE_MODE_GOOD_AFTER_MS = 15u * 60u * 1000u;

// True when an update still pending at `uptime_ms` has run out its time: restart it now.
inline bool ota_confirm_overdue(bool pending, uint32_t uptime_ms) {
  return pending && uptime_ms >= OTA_CONFIRM_LIMIT_MS;
}

// True when the cycle just finished confirms a pending update: it reached the server, /config
// answering (200 or 304) and the overview read answering 200. A cycle whose reads all failed (a
// build that breaks TLS, or gets 404 or 5xx everywhere) leaves it pending for the limit above.
inline bool ota_confirm_now(bool pending, bool config_answered, bool overview_answered) {
  return pending && config_answered && overview_answered;
}

// Whether the pending build `trying`, restarting on purpose (the limit above, or a person at the
// display), is to be taken once more: it has not had its second try (`retried`, the last build given
// one). base-d1001.yaml then forgets it as the build tried, so nothing is refused for its rollback. A
// crash restarts without asking, and is refused.
inline bool ota_try_again(const std::string &trying, const std::string &retried) {
  return !trying.empty() && trying != retried;
}

// Whether that second try waits: until this image has read the overview since it started
// (`overview_live`), so a server that is only half up does not use it up.
inline bool ota_retry_waits(const std::string &offered, const std::string &retried, bool overview_live) {
  return !offered.empty() && offered == retried && !overview_live;
}

// True when `offered` is the build this display rolled back from (`refused`, kept in NVS): the
// offer is refused, so a rolled-back update is not downloaded again every cycle. Another build
// offered is taken (and replaces what is refused once it is tried).
inline bool ota_offer_refused(const std::string &offered, const std::string &refused) {
  return !offered.empty() && offered == refused;
}

// True when an offer is not taken now: the running update is still pending (its outcome, confirmed
// or rolled back, is settled first, so the build recorded as tried is always the one running), or
// the offer is the build this display rolled back from.
inline bool ota_offer_blocked(bool pending, const std::string &offered, const std::string &refused) {
  return pending || ota_offer_refused(offered, refused);
}

// How long updates wait after `fails` failed downloads of one build in a row: none for the first
// two (the next config cycle tries again), then an hour, six hours, and a day from the fifth on. A
// download that ends in a restart counts too (do_ota counts it before it starts), so a display that
// dies in each one is not restarted by it over and over.
static const uint8_t OTA_FAILS_MAX = 5;
inline uint32_t ota_pause_s(uint8_t fails) {
  if (fails < 3) return 0;
  return fails == 3 ? 3600u : fails == 4 ? 6u * 3600u : 24u * 3600u;
}

// Whether updates wait at `now`, the last failure at `since` (epoch seconds; 0: none kept).
inline bool ota_paused(uint8_t fails, uint32_t since, uint32_t now) {
  return since > 0 && now > 0 && now < since + ota_pause_s(fails);
}

// The failures that count against `offered`: those of the build that failed (`failed`). Another build
// starts from none.
inline uint8_t ota_fails_of(const std::string &offered, const std::string &failed, uint8_t fails) {
  return offered == failed ? fails : 0;
}

// A failed download as telemetry reports it: the step, how far it got, the error, the connection's own
// (`cause`, empty when it kept none) and TLS's code, and the internal RAM left (free, and the largest
// piece).
inline std::string ota_failure_text(const char *step, int got, int size, const std::string &error,
                                    const std::string &cause, int tls, unsigned internal_free,
                                    unsigned internal_largest) {
  const std::string why = cause.empty() ? error : error + " (" + cause + ")";
  char buf[200];  // the most telemetry takes (docs/API.md)
  std::snprintf(buf, sizeof(buf), "%s at %d of %d bytes: %s, TLS %s0x%x; internal RAM %u free, %u in one piece", step,
                got, size, why.c_str(), tls < 0 ? "-" : "", (unsigned) (tls < 0 ? -tls : tls), internal_free, internal_largest);
  return buf;
}

// The running image after a boot (base-d1001.yaml on_boot, priority 800). Pending: a bootloader
// built with rollback started an update pending verification; the config cycle confirms it, or the
// limit above rolls it back. Unguarded: a bootloader built without rollback (a display first flashed
// before rollback was on; only a USB flash replaces a bootloader) started an update and left it new:
// nothing can roll it back and a restart only boots it again, so it is marked valid at once and
// reported as updated. Normal: no update this boot.
enum class BootAfter { Normal, Pending, Unguarded };

inline BootAfter boot_after_update(bool pending_verify, bool is_new) {
  if (pending_verify) return BootAfter::Pending;
  return is_new ? BootAfter::Unguarded : BootAfter::Normal;
}

// True when the WiFi radio's firmware (the ESP32-C6's, built into this image: d1001.yaml
// `update: esp32_hosted`) is written now. ESPHome's write marks the running image valid and restarts
// both chips, so it waits until that image is settled: not pending (a pending update would lose its
// rollback) and its firmware_updated report taken by the server (the restart would lose it). It also
// waits while the display runs on a low battery, as do_ota does.
inline bool radio_update_now(bool radio_behind, bool pending, bool report_owed, bool low_battery) {
  return radio_behind && !pending && !report_owed && !low_battery;
}

// Whether `seq`, one of the update record's two sequence numbers (otadata), says the image in app slot
// `slot` (0 or 1) came over the air. The two slots take turns: number n names slot (n - 1) % 2. A USB
// install blanks the record and the bootloader then writes number 1 for it, so every update has a higher
// one, kept as long as its image runs. A blank entry reads UINT32_MAX.
inline bool came_over_the_air(uint32_t seq, int slot) {
  return seq > 1 && seq != UINT32_MAX && (int) ((seq - 1) % 2) == slot;
}

}  // namespace luxtokens_ui
