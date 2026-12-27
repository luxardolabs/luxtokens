// The captive portal takes only an https server, and quotes broadcast network names so they stay
// names. Run with `make unit`.
#include <cstdio>
#include <map>
#include <string>
#include <vector>

#include "../components/luxwx_captive_portal/portal_input.h"

using namespace luxtokens_portal;

static int failures = 0;

static void accepts(std::string url, const std::string &kept, const char *what) {
  if (!valid_server_url(url) || url != kept) {
    std::printf("FAIL accepts %s: '%s'\n", what, url.c_str());
    failures++;
  }
}

static void refuses(std::string url, const char *what) {
  if (valid_server_url(url)) {
    std::printf("FAIL refuses %s: '%s'\n", what, url.c_str());
    failures++;
  }
}

static void quotes(const std::string &in, const std::string &want, const char *what) {
  std::string got = json_escape(in);
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

// Flash as switch_server sees it: strings and bytes by key, "" and 0 when absent, every key at
// most NVS's 15 characters.
struct FakeFlash {
  std::map<std::string, std::string> strs;
  std::map<std::string, uint8_t> bytes;
  bool long_key = false;
  size_t writes = 0;
  void check(const char *k) {
    if (std::string(k).size() > 15) long_key = true;
  }
  std::string str(const char *k) {
    check(k);
    auto it = strs.find(k);
    return it == strs.end() ? "" : it->second;
  }
  void put_str(const char *k, const std::string &v) {
    check(k);
    strs[k] = v;
    writes++;
  }
  uint8_t u8(const char *k) {
    check(k);
    auto it = bytes.find(k);
    return it == bytes.end() ? 0 : it->second;
  }
  void put_u8(const char *k, uint8_t v) {
    check(k);
    bytes[k] = v;
    writes++;
  }
  // Every server a slot names, as lxkeys lists them.
  std::vector<std::string> servers() {
    std::vector<std::string> out;
    for (auto &kv : strs) {
      if (kv.first.rfind("sv_", 0) == 0 && !kv.second.empty()) out.push_back(kv.second);
    }
    return out;
  }
};

static void holds(FakeFlash &f, const std::string &id, const std::string &key, uint8_t claimed, const char *what) {
  if (f.str("device_id") != id || f.str("api_key") != key || f.u8("claimed") != claimed || f.long_key) {
    std::printf("FAIL %s: holds id '%s' key '%s' claimed %d%s\n", what, f.str("device_id").c_str(),
                f.str("api_key").c_str(), f.u8("claimed"), f.long_key ? " (a key over 15 characters)" : "");
    failures++;
  }
}

// A display moved between servers keeps each server's id, key and claim, and gives a key only to
// the server that issued it. `live` is NVS (blanked by the install page's USB flash), `kept` the
// lxkeys partition (not reached by it).
static void claim_on(FakeFlash &live, FakeFlash &kept, const std::string &server, const std::string &id,
                     const std::string &key) {
  live.put_str("device_id", id);  // registered...
  live.put_str("api_key", key);
  remember(live, kept, server);
  live.put_u8("claimed", 1);  // ...and claimed
  remember(live, kept, server);
}

static void usb_flash(FakeFlash &live) { live = FakeFlash(); }

static void per_server_identity() {
  const std::string prod = "https://luxtokens.example.com", dev = "https://dev-luxtokens.example.com";

  // By USB, as the owner moves a display: each flash blanks NVS.
  FakeFlash live, kept;
  claim_on(live, kept, prod, "id-prod", "key-prod");
  usb_flash(live);
  if (recall(live, kept, dev)) {
    std::printf("FAIL prod -> dev by USB: dev was given a key\n");
    failures++;
  }
  holds(live, "", "", 0, "prod -> dev by USB, first time: blank, registers on dev");
  claim_on(live, kept, dev, "id-dev", "key-dev");
  usb_flash(live);
  if (!recall(live, kept, prod)) {
    std::printf("FAIL dev -> prod by USB: prod's key not taken back\n");
    failures++;
  }
  holds(live, "id-prod", "key-prod", 1, "dev -> prod by USB: prod's key and claim back");
  usb_flash(live);
  recall(live, kept, dev);
  holds(live, "id-dev", "key-dev", 1, "prod -> dev by USB again: dev's key back");
  if (kept.long_key || live.long_key) {
    std::printf("FAIL a flash key over NVS's 15 characters\n");
    failures++;
  }

  // Each boot recalls only into a blank identity: a display holding its own key keeps it.
  live.put_str("api_key", "key-dev-new");
  if (recall(live, kept, dev)) {
    std::printf("FAIL recall over a held key\n");
    failures++;
  }

  // A key the server revoked (401) is forgotten, so the next boot registers instead of looping.
  forget(kept, dev);
  usb_flash(live);
  if (recall(live, kept, dev)) {
    std::printf("FAIL a forgotten key came back\n");
    failures++;
  }
  recall(live, kept, prod);
  holds(live, "id-prod", "key-prod", 1, "forgetting dev leaves prod's key");

  // With flash intact (a firmware built for another server): switch_server keeps the old server's
  // identity and leaves none, and the new one's is taken back once the new address is written.
  FakeFlash l2, k2;
  claim_on(l2, k2, prod, "id-prod", "key-prod");
  l2.put_str("claim_code", "ABC123");
  switch_server(l2, k2, prod, dev);
  holds(l2, "", "", 0, "prod -> dev with flash intact: blank");
  if (!l2.str("claim_code").empty()) {
    std::printf("FAIL prod -> dev: a claim code is left to show\n");
    failures++;
  }
  claim_on(l2, k2, dev, "id-dev", "key-dev");
  switch_server(l2, k2, dev, prod);
  holds(l2, "", "", 0, "dev -> prod with flash intact: no key while the address is still dev's");
  recall(l2, k2, prod);
  holds(l2, "id-prod", "key-prod", 1, "dev -> prod with flash intact: prod's key back");
  switch_server(l2, k2, prod, prod);
  holds(l2, "id-prod", "key-prod", 1, "same server: kept");
  switch_server(l2, k2, prod, "https://other.example.com");
  holds(l2, "", "", 0, "a third server: blank");

  // A slot that names another URL (two URLs on one hash) is never given back.
  FakeFlash l3, k3;
  claim_on(l3, k3, "https://a.example.com", "id-a", "key-a");
  bool held = false;
  for (auto &kv : k3.strs) {
    if (kv.second == "https://a.example.com") kv.second = "https://c.example.com", held = true;
  }
  if (!held) {
    std::printf("FAIL a.example.com's slot does not hold its URL\n");
    failures++;
  }
  usb_flash(l3);
  recall(l3, k3, "https://c.example.com");
  holds(l3, "", "", 0, "a slot written for another URL: not given back");

  // No old server (a display from luxwx's firmware): its id and key are dropped, never kept.
  FakeFlash l4, k4;
  l4.put_str("device_id", "id-luxwx");
  l4.put_str("api_key", "key-luxwx");
  switch_server(l4, k4, "", prod);
  holds(l4, "", "", 0, "no old server: blank");
  if (!k4.strs.empty()) {
    std::printf("FAIL no old server: its key was kept\n");
    failures++;
  }

  // The config poll remembers every cycle: an unchanged identity writes nothing.
  // A slot that names its server with :443 is that server's: taken back, and forgotten with it.
  FakeFlash l6, k6;
  claim_on(l6, k6, prod + ":443", "id-prod", "key-prod");
  FakeFlash wiped;
  if (!recall(wiped, k6, prod)) {
    std::printf("FAIL a key kept under the :443 address is not taken back\n");
    failures++;
  }
  holds(wiped, "id-prod", "key-prod", 1, "a wiped display, its server kept as :443");
  forget(k6, prod);
  FakeFlash again;
  if (recall(again, k6, prod)) {
    std::printf("FAIL a revoked key comes back from the :443 slot\n");
    failures++;
  }

  // So is one that names its server with capitals. The slot under the plain address comes first.
  const std::string capitals = "https://LuxTokens.Example.com";
  FakeFlash l7, k7;
  claim_on(l7, k7, capitals, "id-prod", "key-prod");
  usb_flash(l7);
  recall(l7, k7, prod);
  holds(l7, "id-prod", "key-prod", 1, "a wiped display, its server kept with capitals");
  claim_on(l7, k7, prod, "id-prod-2", "key-prod-2");
  usb_flash(l7);
  recall(l7, k7, prod);
  holds(l7, "id-prod-2", "key-prod-2", 1, "both slots held: the plain address's");
  forget(k7, prod);
  usb_flash(l7);
  recall(l7, k7, prod);
  holds(l7, "", "", 0, "a revoked key comes back from neither slot");
  claim_on(l7, k7, prod + "/Lux", "id-path", "key-path");
  usb_flash(l7);
  recall(l7, k7, prod + "/lux");
  holds(l7, "", "", 0, "a path in another case is another address");

  // A slot with no key in it is passed over for the next one of the same server.
  FakeFlash l8, k8;
  claim_on(l8, k8, capitals, "id-prod", "key-prod");
  k8.put_str(slot_key("sv", prod).c_str(), prod);
  usb_flash(l8);
  recall(l8, k8, prod);
  holds(l8, "id-prod", "key-prod", 1, "an empty slot first, the key in the second");
  // A name found where its own slot is another server's (one hash for both) gives nothing.
  FakeFlash l9, k9;
  claim_on(l9, k9, capitals, "id-other", "key-other");
  k9.put_str(slot_key("sv", capitals).c_str(), "https://other.example.com");
  k9.put_str("sv_00000000", capitals);
  usb_flash(l9);
  recall(l9, k9, prod);
  holds(l9, "", "", 0, "another server's slot under this one's name: not given back");

  FakeFlash l5, k5;
  claim_on(l5, k5, prod, "id-prod", "key-prod");
  size_t before = k5.writes;
  remember(l5, k5, prod);
  if (k5.writes != before) {
    std::printf("FAIL remember rewrote an unchanged slot (%zu writes)\n", k5.writes - before);
    failures++;
  }
}


int main() {
  per_server_identity();
  // The network the display holds a password for: ESPHome's saved settings decide, never the C6
  // radio's leftover name (a USB flash wipes the P4's flash, not the radio's).
  quotes(saved_network(false, false, "", "home-iot"), "", "wiped display: SETUP, not the radio's name");
  quotes(saved_network(false, true, "home", "home"), "", "no ESPHome settings: SETUP");
  quotes(saved_network(true, true, "home-iot", "old"), "home-iot", "the portal's name");
  quotes(saved_network(true, false, "", "home-iot"), "home-iot", "ESPHome settings, name from the radio");
  // The 60 s more wait for WiFi: only with ESPHome's own saved settings, never on the radio's
  // leftover name (a USB-flashed display goes to SETUP after 30 s, not 90).
  auto waits = [](bool got, bool want, const char *what) {
    if (got != want) {
      std::printf("FAIL %s: got %d, want %d\n", what, got, want);
      failures++;
    }
  };
  waits(extend_wifi_wait(false, false, "home-iot"), false, "wiped display: no wait on the radio's name");
  waits(extend_wifi_wait(false, true, "home-iot"), true, "saved settings, not yet connected: wait");
  waits(extend_wifi_wait(true, true, "home-iot"), false, "connected: no wait");
  waits(extend_wifi_wait(false, true, ""), false, "no network named: no wait");
  accepts("https://luxtokens.example.net", "https://luxtokens.example.net", "a host");
  accepts("https://luxtokens.example.net//", "https://luxtokens.example.net", "trailing slashes");
  accepts("https://Tokens.Example.COM", "https://tokens.example.com", "a host with capitals, in lower case");
  accepts("HTTPS://Tokens.Example.com:443/Lux/", "https://tokens.example.com/Lux", "scheme and host in lower case, the path as typed");
  refuses("HTTP://tokens.example.com", "plain http with capitals");
  accepts("https://10.0.0.5:8443/lux", "https://10.0.0.5:8443/lux", "address, port and path");
  refuses("http://luxtokens.example.net", "plain http: the key would cross in clear");
  refuses("http://6.6.6.6", "plain http");
  refuses("ftp://x.example", "another scheme");
  refuses("https://", "no host");
  refuses("https://luxtokens.example.net@evil.example", "userinfo before the host");
  refuses("https://a.example/\"x", "a quote");
  refuses("https://a.example/<svg>", "markup");
  refuses("https://a .example", "a space");
  refuses("https://a.example/\\x", "a backslash");
  refuses("https://" + std::string(130, 'a') + ".example", "too long");
  refuses("", "empty");
  // An address pasted from the browser's bar: its query or fragment would ride every request.
  refuses("https://luxtokens.example.net/trends?range=7d", "a query");
  refuses("https://luxtokens.example.net/#today", "a fragment");
  // No host right after the scheme.
  refuses("https://?x", "no host, a query");
  refuses("https://#", "no host, a fragment");
  refuses("https://:443", "no host, a port");
  refuses("https:///luxtokens.example.net", "an empty host before a path");
  refuses("https://.example", "a host that starts with a dot");

  // :443 is https's own port, which the server's links leave out.
  accepts("https://lux.example.com:443", "https://lux.example.com", "https's own port is dropped");
  accepts("https://lux.example.com:443/lux", "https://lux.example.com/lux", "the port dropped before a path");
  accepts("https://lux.example.com:4430", "https://lux.example.com:4430", "another port stays");
  accepts("https://lux.example.com/a:443", "https://lux.example.com/a:443", "a path is left alone");

  // ESP-IDF's settings: a 32-byte name fills its field, and the password is the field after it.
  {
    struct { uint8_t ssid[32]; uint8_t password[64]; } f = {};
    const std::string name(32, 'n'), key(64, 'k');
    if (!wifi_fields(name, key, f.ssid, 32, f.password, 64) || field_text(f.ssid, 32) != name ||
        field_text(f.password, 64) != key) {
      std::printf("FAIL a full name and key go in and come out whole, the name alone\n");
      failures++;
    }
    if (wifi_fields(name + "n", "", f.ssid, 32, f.password, 64) || wifi_fields("a", key + "k", f.ssid, 32, f.password, 64) ||
        wifi_fields("", "x", f.ssid, 32, f.password, 64)) {
      std::printf("FAIL a name or key past its field, or no name, is refused\n");
      failures++;
    }
  }
  quotes(list_row_name("Ca\nfe\t\x7f"), "Ca?fe??", "a control character never makes a row of the WiFi list");
  quotes(list_row_name("Caf\xc3\xa9"), "Caf\xc3\xa9", "UTF-8 stays");

  // A claimed display takes no server change from the portal (a factory reset first).
  if (may_change_server(true) || !may_change_server(false)) {
    std::printf("FAIL a claimed display refuses a server change\n");
    failures++;
  }

  // The server at boot (boot_server).
  const std::string dev = "https://dev-luxtokens.example.net";
  const std::string prod = "https://luxtokens.example.net";
  const std::string mine = "https://lux.example.org";
  struct Case {
    std::string stored, stored_builtin;
    bool set_in_portal;
    std::string builtin;
    bool by_ota;
    std::string want;
    bool write, forget;
    const char *what;
  };
  for (const Case &c : std::vector<Case>{
           {"", "", false, prod, false, prod, true, true, "first boot: the built-in, written, any old identity forgotten"},
           {"", "", false, dev, true, dev, true, true, "no server held, after an OTA: the built-in, any identity of another server's forgotten"},
           {"", "", false, "", false, "", true, false, "no server held, none built in: nothing to forget"},
           {dev, dev, false, dev, false, dev, false, false, "same image again: kept"},
           {dev, dev, false, prod, false, prod, true, true, "prod image over USB on a dev display: moves, forgets dev's key"},
           {mine, dev, true, prod, false, mine, false, false, "a server chosen in the portal stays"},
           {prod, dev, false, prod, false, prod, true, false, "built-in now matches: recorded, key kept"},
           // A dev build served as an OTA to a claimed prod display: its server sent it; it stays.
           {prod, prod, false, dev, true, prod, false, false, "dev image by OTA on a prod display: stays on prod, nothing to write"},
           {prod, prod, false, prod, true, prod, false, false, "same built-in by OTA: nothing to write"},
           {"", "", false, "https://LuxTokens.Example.net", false, prod, true, true, "a built-in with capitals is taken in lower case"},
           {prod, dev, false, "https://LuxTokens.Example.net", false, prod, true, false, "the server held, built in with capitals: key kept"},
       }) {
    BootServer b = boot_server(c.stored, c.stored_builtin, c.set_in_portal, c.builtin, c.by_ota);
    if (b.server != c.want || b.write != c.write || b.forget_identity != c.forget) {
      std::printf("FAIL boot %s: server '%s' write %d forget %d\n", c.what, b.server.c_str(), b.write,
                  b.forget_identity);
      failures++;
    }
  }

  // A release image (built for prod) sent by OTA to a dev display, then a reboot: the display stays
  // on dev with its key, at both boots. The same image installed over USB then moves it to prod.
  {
    std::string stored = dev, stored_builtin = dev;
    BootServer first = boot_server(stored, stored_builtin, false, prod, true);
    if (first.write) stored_builtin = prod;  // as the boot code writes server_builtin
    BootServer second = boot_server(stored, stored_builtin, false, prod, true);
    if (boot_server(stored, stored_builtin, false, prod, false).server != prod) {
      std::printf("FAIL release image by OTA, then over USB: stays on dev\n");
      failures++;
    }
    if (first.server != dev || first.forget_identity || second.server != dev || second.forget_identity) {
      std::printf("FAIL release image by OTA: first '%s' forget %d, then '%s' forget %d\n", first.server.c_str(),
                  first.forget_identity, second.server.c_str(), second.forget_identity);
      failures++;
    }
  }

  // The install page's config block (lxcfg): the server only from an intact block.
  {
    // zlib.crc32(b"https://luxtokens.example.net") == 0x11f9fc9a (Python's, the server's CRC).
    if (crc32_ieee((const uint8_t *)"https://luxtokens.example.net", 29) != 0x11f9fc9au) {
      std::printf("FAIL crc32 is not zlib's\n");
      failures++;
    }
    auto block = [](const std::string &url, int crc_delta, size_t len_field) {
      std::vector<uint8_t> b(4096, 0xFF);
      const char magic[8] = {'L', 'X', 'C', 'F', 'G', '1', 0, 0};
      for (int i = 0; i < 8; i++) b[i] = (uint8_t)magic[i];
      b[8] = (uint8_t)(len_field & 0xFF);
      b[9] = (uint8_t)(len_field >> 8);
      for (size_t i = 0; i < url.size(); i++) b[10 + i] = (uint8_t)url[i];
      uint32_t crc = crc32_ieee((const uint8_t *)url.data(), url.size()) + crc_delta;
      for (int i = 0; i < 4; i++) b[10 + url.size() + i] = (uint8_t)(crc >> (8 * i));
      return b;
    };
    auto from = [](const std::vector<uint8_t> &b) { return lxcfg_server(b.data(), b.size()); };
    quotes(from(block(prod, 0, prod.size())), prod, "an intact block: its server");
    quotes(from(block(prod + "/", 0, prod.size() + 1)), prod, "a trailing slash dropped");
    quotes(from(block(prod, 1, prod.size())), "", "a wrong CRC: nothing");
    quotes(from(block(prod, 0, 0)), "", "length 0: nothing");
    quotes(from(block(prod, 0, 201)), "", "length past 200: nothing");
    quotes(from(block("http://luxtokens.example.net", 0, 28)), "", "plain http: nothing");
    std::vector<uint8_t> erased(4096, 0xFF);
    quotes(from(erased), "", "an erased partition: nothing");
    auto bad_magic = block(prod, 0, prod.size());
    bad_magic[5] = '2';
    quotes(from(bad_magic), "", "another format version: nothing");
    quotes(lxcfg_server(nullptr, 0), "", "no partition: nothing");
    std::string nul = std::string("https://a.example") + '\0' + "x";
    quotes(from(block(nul, 0, nul.size())), "", "a NUL inside: nothing");
  }

  quotes("HomeNetwork", "HomeNetwork", "a plain name");
  quotes("a\"b", "a\\\"b", "a quote");
  quotes("a\\b", "a\\\\b", "a backslash");
  quotes(std::string("a\nb"), "a\\u000ab", "a control character");
  quotes("<svg onload=s=`http://6.6.6.6`>", "<svg onload=s=`http://6.6.6.6`>",
         "markup stays as text in the JSON (the page draws it with textContent)");

  // GET /config's status: only an explicit one changes the claim; a broken answer changes nothing.
  if (config_status("active") != ConfigStatus::Active || config_status("unclaimed") != ConfigStatus::Unclaimed ||
      config_status("disabled") != ConfigStatus::Disabled || config_status("") != ConfigStatus::Unknown ||
      config_status("Active") != ConfigStatus::Unknown || config_status("deleted") != ConfigStatus::Unknown) {
    std::printf("FAIL config_status: only active, unclaimed and disabled are known\n");
    failures++;
  }

  if (failures) {
    std::printf("%d failed\n", failures);
    return 1;
  }
  std::printf("portal_input: all passed\n");
  return 0;
}
