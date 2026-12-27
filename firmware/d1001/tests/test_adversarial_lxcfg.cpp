// The install page's config block (lxcfg) and the published build (no server built in), as the
// attack rounds tried to break them: the block parser's edge cases, boot_server through
// OTA, rollback and a USB install over a configured display, and the portal's server rule. Run with
// `make unit`.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "../components/luxwx_captive_portal/portal_input.h"

using namespace luxtokens_portal;

static int failures = 0;

static void check(bool ok, const char *what) {
  if (!ok) {
    std::printf("FAIL %s\n", what);
    failures++;
  }
}

// A 4 KB lxcfg block as the install page writes it (rest 0xFF).
static std::vector<uint8_t> block(const std::string &url, size_t size = 4096, int len_override = -1,
                                  bool bad_crc = false) {
  std::vector<uint8_t> b(size, 0xFF);
  const uint8_t magic[8] = {'L', 'X', 'C', 'F', 'G', '1', 0, 0};
  std::memcpy(b.data(), magic, 8);
  size_t len = len_override >= 0 ? (size_t)len_override : url.size();
  b[8] = (uint8_t)(len & 0xFF);
  b[9] = (uint8_t)(len >> 8);
  if (10 + url.size() + 4 <= size) {
    std::memcpy(b.data() + 10, url.data(), url.size());
    uint32_t crc = crc32_ieee((const uint8_t *)url.data(), url.size());
    if (bad_crc) crc ^= 1;
    for (int i = 0; i < 4; i++) b[10 + url.size() + i] = (uint8_t)(crc >> (8 * i));
  }
  return b;
}

static std::string parse(const std::vector<uint8_t> &b) { return lxcfg_server(b.data(), b.size()); }

int main() {
  // zlib's CRC-32 check value ("123456789" -> 0xCBF43926).
  check(crc32_ieee((const uint8_t *)"123456789", 9) == 0xCBF43926u, "crc32 is zlib's");

  // Parser edge cases.
  check(parse(block("https://lux.example.com")) == "https://lux.example.com", "lxcfg: a good block");
  check(parse(block("https://lux.example.com/")) == "https://lux.example.com", "lxcfg: trailing slash dropped");
  check(parse(block("http://lux.example.com")).empty(), "lxcfg: http refused");
  check(parse(block("https://lux.example.com", 4096, -1, true)).empty(), "lxcfg: bad CRC refused");
  check(parse(block("https://lux.example.com", 4096, 0)).empty(), "lxcfg: length 0 refused");
  check(parse(block("https://lux.example.com", 4096, 0xFFFF)).empty(), "lxcfg: erased length 0xFFFF refused");
  check(parse(std::vector<uint8_t>(4096, 0xFF)).empty(), "lxcfg: erased partition refused");
  check(parse(block("https://a.example.com", 10 + 21 + 4)) == "https://a.example.com", "lxcfg: block exactly fits");
  check(parse(block("https://a.example.com", 10 + 21 + 3)).empty(), "lxcfg: block one byte short refused");
  check(parse(block("https://a.example.com", 9)).empty(), "lxcfg: 9-byte partition refused");
  std::string nul("https://a.example.com\0.evil.com", 31);
  check(parse(block(nul)).empty(), "lxcfg: embedded NUL refused");
  check(parse(block("https://evil@a.example.com")).empty(), "lxcfg: user@ refused");
  check(parse(block("https://" + std::string(150, 'a') + ".com")).empty(), "lxcfg: over 128 refused");
  // A length field longer than the URL the CRC was computed on.
  check(parse(block("https://a.example.com", 4096, 22)).empty(), "lxcfg: length one longer than URL refused");

  // boot_server through OTA and rollback.
  const std::string DEV = "https://dev-luxtokens.example.com";
  const std::string PROD = "https://luxtokens.example.com";
  {
    // OTA from a dev server to the release image (built-in empty), then a plain reboot.
    BootServer first = boot_server(DEV, DEV, false, "", true);
    check(first.server == DEV && !first.write && !first.forget_identity, "OTA dev->release: first boot keeps dev");
    BootServer later = boot_server(DEV, DEV, false, "", true);
    check(later.server == DEV && !later.forget_identity, "OTA dev->release: later boot keeps dev");
    // Rollback: the dev image installed over USB boots again, its own built-in on record. One recorded
    // as "" by the update (a build that writes it at its first boot) keeps the claim too.
    for (const std::string &recorded : {DEV, std::string()}) {
      BootServer rb = boot_server(DEV, recorded, false, DEV, false);
      check(rb.server == DEV && !rb.forget_identity, "OTA rollback to dev image keeps the claim");
    }
  }

  // The browser installer (published factory image, built-in empty) flashed over USB on a display
  // that holds a server it never chose in the portal (a `make flash` build, server_set 0): it keeps
  // that server and its claim.
  {
    BootServer b = boot_server(DEV, DEV, false, "", false);
    if (b.forget_identity || b.server != DEV) {
      std::printf("FAIL installer over a configured display: server '%s' (was '%s'), forget_identity=%d,"
                  " write=%d: the claim is erased and the display has no server\n",
                  b.server.c_str(), DEV.c_str(), (int)b.forget_identity, (int)b.write);
      failures++;
    }
    BootServer p = boot_server(PROD, PROD, false, "", false);
    check(!p.forget_identity && p.server == PROD, "installer over a prod-built display keeps prod and its claim");
  }

  // The install page's block at boot (install_step): a display holding no server takes it and
  // forgets the id, key and claim it holds (one from luxwx's firmware, which keeps the same keys
  // and no server_url), so that key never goes to the new server; a display holding one keeps it.
  {
    InstallStep fresh = install_step("", PROD);
    check(fresh.take && fresh.forget_identity, "no server held: takes the block and forgets any identity");
    InstallStep held = install_step(DEV, PROD);
    check(!held.take && !held.forget_identity, "a server held: the block changes nothing");
    InstallStep none = install_step("", "");
    check(!none.take && !none.forget_identity, "no block: nothing changes");
  }

  // The portal's server rule (portal_server, as handle_wifisave applies it): a claimed display that
  // holds no server takes a first one; a server is needed when none is held; a claimed display's
  // server changes only after a reset.
  {
    std::string stored = boot_server("", "", false, "", false).server;  // "" kept, written
    std::string entered = PROD;
    valid_server_url(entered);
    check(portal_server(entered, stored, true) == PortalServer::Ok,
          "claimed display with no stored server: a first server is taken");
    check(portal_server("", "", true) == PortalServer::Needed, "no server held, none entered: needed");
    check(portal_server("", PROD, true) == PortalServer::Ok, "a server held, none entered: kept");
    check(portal_server(DEV, PROD, true) == PortalServer::ClaimedChange, "claimed: a change is refused");
    check(portal_server(DEV, PROD, false) == PortalServer::Ok, "unclaimed: a change is taken");
    check(portal_server(PROD, PROD, true) == PortalServer::Ok, "claimed: the same server again is fine");
  }

  if (failures) {
    std::printf("%d failure(s)\n", failures);
    return 1;
  }
  std::printf("adversarial_lxcfg: all passed\n");
  return 0;
}
