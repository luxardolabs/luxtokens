// config_version.h: a usage answer whose config_version differs from the one the display's last
// /config held asks for /config at once (docs/API.md "Usage reads"), once per version, and only a
// version the API sends (16 hex characters). Run with `make unit`.
#include <cstdio>
#include <string>

#include "../common/d1001/config_version.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(bool got, bool want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %d, want %d\n", what, got, want);
    failures++;
  }
}

int main() {
  const std::string A = "0123456789abcdef", B = "fedcba9876543210";

  expect(valid_config_version(A), true, "16 hex characters");
  expect(valid_config_version("0123456789ABCDEF"), true, "upper-case hex");
  expect(valid_config_version(""), false, "empty");
  expect(valid_config_version("0123456789abcde"), false, "15 characters");
  expect(valid_config_version("0123456789abcdeg"), false, "a character that is not hex");

  // Before the first /config the display holds no version: the cycle reads /config anyway.
  expect(config_version_changed(A), false, "nothing held yet");

  hold_config_version(A);
  expect(config_version_changed(A), false, "the held version");
  expect(config_version_changed(""), false, "an answer with no version (an older server)");
  expect(config_version_changed("not-a-version!!!"), false, "a malformed version");
  expect(config_version_changed(B), true, "another version asks for /config");
  expect(config_version_changed(B), false, "asked once: a /config that fails is not asked again on every read");

  // The /config that answers holds the new version; a later change asks again.
  hold_config_version(B);
  expect(config_version_changed(B), false, "the new version held");
  expect(config_version_changed(A), true, "a later change asks again");

  // A /config without a version (an older server) keeps what is held.
  hold_config_version("");
  expect(config_version_changed(B), false, "an empty /config version changes nothing held");

  if (failures) {
    std::printf("test_config_version: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("config_version: all passed\n");
  return 0;
}
