// status_line.h tells a refusal the firmware cannot get past (red, "Needs action") from a failure
// it retries on its own (amber, "Retrying"). Run with `make unit`.
#include <cstdio>
#include <string>

#include "../common/d1001/status_line.h"

using namespace luxwx_status;

static int failures = 0;

static void expect(bool got, bool want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %d, want %d\n", what, got, want);
    failures++;
  }
}

static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

int main() {
  // A refusal retrying cannot fix: the server said no to this request.
  expect(needs_action("config_fetch_failed", "HTTP 403"), true, "403 needs action");
  expect(needs_action("register_failed", "HTTP 422"), true, "422 needs action");
  expect(needs_action("usage_fetch_failed", "HTTP 404"), true, "404 needs action");
  expect(needs_action("device_disabled", ""), true, "disabled needs action");
  expect(needs_action("ota_low_battery", "3.3V"), true, "low battery needs action");

  // Rate limited (docs/API.md: 429 with Retry-After past the per-address limits) or a request
  // timeout: the next cycle asks again and gets through, so it is retried, not a dead end.
  expect(needs_action("config_fetch_failed", "HTTP 429"), false, "429 retries");
  expect(needs_action("register_failed", "HTTP 429"), false, "429 on register retries");
  expect(needs_action("usage_fetch_failed", "HTTP 408"), false, "408 retries");
  expect(line("usage_fetch_failed", "HTTP 429"), "Retrying: usage (HTTP 429)", "429 line");
  // The history keeps the whole line; the footer's pill has the short one.
  expect(line("firmware_download_failed", "read at 1 of 2 bytes: ESP_FAIL"), "Retrying: update (read at 1 of 2 bytes: ESP_FAIL)", "download line");
  expect(pill("firmware_download_failed", "read at 1 of 2 bytes: ESP_FAIL"), "Retrying: update (failed)", "download pill");
  expect(line("ota_paused", "downloads failed, next try at 9:21 PM"), "Retrying: update (downloads failed, next try at 9:21 PM)", "pause line");
  expect(pill("ota_paused", "downloads failed, next try at 9:21 PM"), "Retrying: update at 9:21 PM", "pause pill");
  expect(pill("usage_fetch_failed", "HTTP 503"), "Retrying: usage (HTTP 503)", "a short line is its own pill");
  // The gear panel's save names its step.
  expect(line("settings_save_failed", "connection error"), "Not saved: settings (no connection)", "a failed save is not retried");
  expect(pill("settings_save_failed", "HTTP 422"), "Not saved: settings (422)", "a refused save");
  // Tried once a start, or never again: never "Retrying".
  expect(needs_action("ota_radio_failed", ""), true, "the radio is written once a start");
  expect(needs_action("ota_refused", ""), true, "a link on another address");
  expect(line("no_server", "install").compare(0, 24, "Needs action: no server "), 0, "no server to ask");

  // Server and network failures retry.
  expect(needs_action("usage_fetch_failed", "HTTP 503"), false, "503 retries");
  expect(needs_action("usage_fetch_failed", "connection error"), false, "no connection retries");
  expect(line("usage_fetch_failed", "connection error"), "Retrying: usage (no connection)",
         "connection line");

  // What a failed read adds for the server stays off the screen, its pill, its history and its kind.
  record("usage_fetch_failed", "connection error [month, 312 ms, held, then new connection]", "Dec 26 9:21 PM");
  expect(state().text, "Retrying: usage (offline)", "a reported read's pill");
  expect(state().history.front(), "Dec 26 9:21 PM  Retrying: usage (no connection)", "a reported read's history");
  record("usage_fetch_failed", "HTTP 404 [trends, 40 ms, held connection]", "");
  expect(state().text, "Needs action: usage (404)", "a refused read's pill");
  expect(state().action, true, "a refused read needs action");
  expect(said_why("moved to [Desk 2]"), "moved to [Desk 2]", "another message's brackets are its own");

  if (failures) {
    std::printf("test_status_line: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("status_line: all passed\n");
  return 0;
}
