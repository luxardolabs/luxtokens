// ota_confirm.h: an updated image that has not finished a config, telemetry and usage cycle within
// OTA_CONFIRM_LIMIT_MS of booting is restarted while still pending, so the bootloader boots the
// previous image again; one that has finished, or a boot that is no update, is never restarted. The
// limit stays under safe_mode's boot_is_good_after (d1001.yaml), so safe_mode never confirms an image
// first. Run with `make unit`.
#include <cstdint>
#include <cstdio>

#include "../common/d1001/ota_confirm.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(bool got, bool want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %d, want %d\n", what, got, want);
    failures++;
  }
}

int main() {
  // Three failed downloads of one build in a row make updates wait: an hour, six, then a day.
  expect(ota_pause_s(2) == 0, true, "two failures: the next cycle tries again");
  expect(ota_pause_s(3) == 3600 && ota_pause_s(4) == 6 * 3600, true, "an hour, then six");
  expect(ota_pause_s(OTA_FAILS_MAX) == 86400 && ota_pause_s(255) == 86400, true, "a day at most");
  expect(ota_paused(3, 1000, 1000 + 3599), true, "inside the hour");
  expect(ota_paused(3, 1000, 1000 + 3600), false, "the hour is over");
  expect(ota_paused(2, 1000, 1001), false, "two failures never wait");
  expect(ota_paused(3, 0, 1001) || ota_paused(3, 1000, 0), false, "no time kept, or no clock: no wait");
  expect(ota_fails_of("V2", "V2", 4) == 4 && ota_fails_of("V3", "V2", 4) == 0, true, "another build starts from none");
  std::string longest = ota_failure_text("connect", 6291456, 6291456, "ESP_ERR_HTTP_CONNECT", "ESP_ERR_ESP_TLS_CANNOT_RESOLVE_HOSTNAME", -0x7f00, 768 * 1024, 768 * 1024);
  expect(longest.size() < 200 && longest.find("in one piece") != std::string::npos, true, "the longest failure fits telemetry");

  expect(ota_confirm_overdue(true, 0), false, "a pending update just booted");
  expect(ota_confirm_overdue(true, OTA_CONFIRM_LIMIT_MS - 1), false, "a pending update inside the limit");
  expect(ota_confirm_overdue(true, OTA_CONFIRM_LIMIT_MS), true, "a pending update at the limit restarts");
  expect(ota_confirm_overdue(true, OTA_CONFIRM_LIMIT_MS * 3), true, "a pending update past the limit restarts");
  expect(ota_confirm_overdue(false, OTA_CONFIRM_LIMIT_MS * 3), false, "a confirmed update, or no update, never restarts");
  expect(OTA_CONFIRM_LIMIT_MS == 10u * 60u * 1000u, true, "the limit is 10 minutes");
  expect(OTA_CONFIRM_LIMIT_MS < SAFE_MODE_GOOD_AFTER_MS, true, "the limit is under safe_mode's boot_is_good_after");

  // A cycle confirms a pending update only when it reached the server: /config answered (200 or
  // 304) and the overview read answered 200. A cycle whose reads all failed (TLS, 404, 5xx) leaves
  // it pending, and the limit above rolls it back.
  expect(ota_confirm_now(true, true, true), true, "pending, config and overview answered: confirm");
  expect(ota_confirm_now(true, false, true), false, "config never answered: stay pending");
  expect(ota_confirm_now(true, true, false), false, "overview never answered: stay pending");
  expect(ota_confirm_now(true, false, false), false, "nothing answered: stay pending");
  expect(ota_confirm_now(false, true, true), false, "nothing pending: nothing to confirm");

  // An update the display rolled back is refused when offered again, until another build is offered.
  expect(ota_offer_refused("2026.12.6+abc1234", "2026.12.6+abc1234"), true, "the rolled-back build is refused");
  expect(ota_offer_refused("2026.12.6+def5678", "2026.12.6+abc1234"), false, "another build is taken");
  expect(ota_offer_refused("2026.12.6+abc1234", ""), false, "nothing rolled back: taken");
  expect(ota_offer_refused("", "2026.12.6+abc1234"), false, "an offer naming no version is not refused by name");

  // One restarted on purpose before it was confirmed is taken once more, and not a third time.
  expect(ota_try_again("2026.12.6+abc1234", ""), true, "given up on once: taken again");
  expect(ota_try_again("2026.12.6+abc1234", "2026.12.6+def5678"), true, "another build had its second try: this one has its own");
  expect(ota_try_again("2026.12.6+abc1234", "2026.12.6+abc1234"), false, "given up on twice: refused");
  expect(ota_try_again("", ""), false, "no build named: nothing to take");
  // The second try waits for a server that answers everything the confirmation needs.
  expect(ota_retry_waits("2026.12.6+abc1234", "2026.12.6+abc1234", false), true, "no overview read yet: wait");
  expect(ota_retry_waits("2026.12.6+abc1234", "2026.12.6+abc1234", true), false, "the overview read: go");
  expect(ota_retry_waits("2026.12.6+def5678", "2026.12.6+abc1234", false), false, "a first try never waits");

  // No update is started while the running one is still pending: its outcome (confirmed, or rolled
  // back and refused) is settled first, so the build tried is always the one running.
  expect(ota_offer_blocked(true, "2026.12.6+def5678", ""), true, "pending: another build waits");
  expect(ota_offer_blocked(false, "2026.12.6+abc1234", "2026.12.6+abc1234"), true, "the refused build waits");
  expect(ota_offer_blocked(false, "2026.12.6+def5678", "2026.12.6+abc1234"), false, "confirmed, another build: taken");

  // How a boot after an update is handled, from the running image's state. A bootloader built with
  // rollback starts an update pending verification; one built without it (a display first flashed
  // before rollback was on) leaves it new, and restarting it would only boot it again.
  expect(boot_after_update(true, false) == BootAfter::Pending, true, "pending verify: confirm or roll back");
  expect(boot_after_update(false, true) == BootAfter::Unguarded, true, "new: no rollback to wait for");
  expect(boot_after_update(false, false) == BootAfter::Normal, true, "valid: no update this boot");
  expect(came_over_the_air(1, 0), false, "number 1: a USB install");
  expect(came_over_the_air(2, 1), true, "number 2, slot 1: the first update");
  expect(came_over_the_air(2, 0), false, "number 2 names slot 1, not the USB install in slot 0");
  expect(came_over_the_air(3, 0), true, "number 3, slot 0: the next update");
  expect(came_over_the_air(UINT32_MAX, 0), false, "a blank entry");
  expect(came_over_the_air(0, 1), false, "no entry");

  // The WiFi radio's firmware (the C6's, built into this image) is written only once the running
  // image is settled: its own update confirmed and reported. Writing it marks the running image valid
  // and restarts, so a pending update would never roll back, and an unsent firmware_updated report
  // would be lost.
  expect(radio_update_now(true, false, false, false), true, "radio behind, image settled: write it");
  expect(radio_update_now(false, false, false, false), false, "radio current: nothing to write");
  expect(radio_update_now(true, true, false, false), false, "image still pending: wait for its outcome");
  expect(radio_update_now(true, false, true, false), false, "firmware_updated not reported yet: wait");
  expect(radio_update_now(true, false, false, true), false, "on battery and low: wait");

  if (failures) {
    std::printf("test_ota_confirm: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("ota_confirm: all passed\n");
  return 0;
}
