// The setup portal (captive_portal.cpp, dns_server_esp32_idf.cpp, portal_input.h) and the YAML's WiFi
// lambdas, cut from their files by run.sh, over the stand-ins in stub/. With an argument, only the
// scan list read while scans finish, under the address sanitizer.
#include "captive_portal.h"
#include "portal_input.h"
#include "luxwx_nvs.h"
#include "ota_confirm.h"
#include <thread>
#include <atomic>
#include <algorithm>
#include <map>
#include <unistd.h>
using namespace esphome;
static int failures = 0;
static void result(bool ok, const char *kind, const std::string &what) { if (!ok) { printf("FAIL [%s] %s\n", kind, what.c_str()); fflush(stdout); failures++; } }
static captive_portal::CaptivePortal *portal() { static web_server_base::WebServerBase b; static auto *p = new captive_portal::CaptivePortal(&b); return p; }
static void reset() { radio = Radio(); nvs.clear(); g_log.clear(); *&wifi::global_wifi_component->saved_ssid = ""; wifi::global_wifi_component->saved_psk = ""; wifi::global_wifi_component->saves = 0; portal()->deferred.clear(); wifi::global_wifi_component->clear_sta(); g_main_loop = [] { portal()->run_deferred(); }; }
static std::string save(const std::string &ssid, const std::string &psk, const std::string &server = "https://lux.example.com") {
  AsyncWebServerRequest r; r.url = "/wifisave"; r.args = {{"ssid", ssid}, {"psk", psk}, {"server", server}}; portal()->handleRequest(&r); portal()->run_deferred(); return r.body; }
static bool ok(const std::string &b) { return b.find("true") != std::string::npos; }

static void t_lengths() {
  const std::string s31(31, 'a'), s32(32, 'a'), p63(63, 'p'), hex64(64, 'b');
  reset(); radio.nets = {{s31, "password1"}}; result(ok(save(s31, "password1")), "control", "portal joins a 31-byte network name");
  reset(); radio.nets = {{s32, "password1"}}; std::string b = save(s32, "password1"); result(ok(b), "edge", "portal joins a 32-byte network name: " + b);
  reset(); radio.nets = {{"Home", p63}}; result(ok(save("Home", p63)), "control", "portal joins with a 63-character password");
  reset(); radio.nets = {{"Home", hex64}}; b = save("Home", hex64); result(ok(b), "edge", "portal joins with a 64-digit hex key: " + b);
  reset(); radio.nets = {{"Home", p63}}; b = save("Home", p63 + "X"); auto *w = wifi::global_wifi_component;
  result(!ok(b) || w->saved_psk == p63, "edge", "password with one character too many: tested cut to 63 (" + b + "), saved as " + std::to_string(w->saved_psk.size()) + " characters");
}

#define id(x) x
static std::string saved_ssid, ap_pin;
// state_machine's two reads of the saved network's name, and the 30 s wait's, cut from the YAML.
static std::string boot_reads_ssid(bool has_sta) {
  wifi::global_wifi_component->sta = has_sta; saved_ssid.clear();
  {
#include "saved_first.inc"
  }
  std::string first = saved_ssid;
  {
#include "saved_again.inc"
  }
  return first == saved_ssid ? first : first + " then " + saved_ssid;
}
static void t_password_shown() {
  // ESPHome's own save (improv over USB, wifi_component_esp_idf.cpp:448-449): both fields memcpy'd at full size, no NUL after 32.
  auto improv = [](const std::string &s, const std::string &p) { reset(); memcpy(radio.sta.sta.ssid, s.data(), s.size()); memcpy(radio.sta.sta.password, p.data(), p.size()); };
  improv(std::string(31, 'a'), "hunter2-secret"); std::string s = boot_reads_ssid(true);
  result(s == std::string(31, 'a') && g_log.find("hunter2") == std::string::npos, "control", "31-byte name read back alone: " + s);
  improv(std::string(32, 'a'), "hunter2-secret"); s = boot_reads_ssid(true);
  result(s == std::string(32, 'a') && g_log.find("hunter2") == std::string::npos, "edge", "32-byte name read back alone; screen text and log: " + g_log);
}

// on_boot's two PIN lambdas, before WiFi's setup starts the access point from its settings, then the portal.
static void boot_makes_pin() {
  {
#include "pin.inc"
  }
  {
#include "pin_set.inc"
  }
}
static std::string ap_password_at_start() { wifi::global_wifi_component->ap_ = {"luxtokens-Setup", "00000000"}; boot_makes_pin();
  memset(&radio.ap, 0, sizeof radio.ap); strcpy((char *) radio.ap.ap.password, wifi::global_wifi_component->ap_.password.c_str()); radio.ap.ap.authmode = WIFI_AUTH_WPA2_PSK; portal()->start(); return field(radio.ap.ap.password, 64); }
static void t_default_pin() {
  reset(); nvs["ap_pin"] = "48151623"; std::string p = ap_password_at_start(); result(p == "48151623" && ap_pin == p, "control", "a later boot's AP password is the PIN: " + p);
  result(wifi::global_wifi_component->ap_.password == "48151623", "control", "ESPHome's own access point settings hold the PIN: " + wifi::global_wifi_component->ap_.password);
  reset(); p = ap_password_at_start(); result(!g_random_on && p.size() == 8 && p != "00000000" && p == nvs["ap_pin"] && ap_pin == p, "first boot", "the AP starts with the PIN the screen shows: AP " + p + ", kept '" + nvs["ap_pin"] + "'");
  result(g_log.find(p) == std::string::npos || p == "00000000", "first boot", "the PIN is not logged: " + g_log);
}

// A display whose saved network is away (state 5, portal up): ESPHome keeps trying it from the main loop
// (WIFI_COOLDOWN_WITH_AP_ACTIVE_MS 30 s between rounds) with wifi_sta_connect_ (wifi_component_esp_idf.cpp:488-520): get_config, compare, disconnect, set_config, connect.
static void t_retry_clobbers() {
  auto *w = wifi::global_wifi_component;
  auto esphome_retry = [w] { if (!w->has_sta()) return; wifi_config_t c{}, cur; strcpy((char *) c.sta.ssid, w->sta_.ssid.c_str()); strcpy((char *) c.sta.password, w->sta_.password.c_str()); c.sta.scan_method = 1; esp_wifi_get_config(WIFI_IF_STA, &cur);
    if (memcmp(&cur, &c, sizeof c)) esp_wifi_disconnect(); esp_wifi_set_config(WIFI_IF_STA, &c); esp_wifi_connect(); };
  auto away = [w] { reset(); radio.mode = WIFI_MODE_APSTA; nvs["server_url"] = "https://lux.example.com"; nvs["claimed"] = "1"; w->set_sta({"OldNet", "oldpass1"}); };
  for (bool retry : {false, true}) {
    away(); radio.nets = {{"NewNet", "newpass1", 4000}};
    bool done = false; if (retry) radio.tick = [&] { if (radio.now >= 2000 && !done) { done = true; esphome_retry(); } };
    std::string b = save("NewNet", "newpass1", ""); result(ok(b), retry ? "retry" : "control", std::string("right password, ESPHome retry during the test=") + (retry ? "yes" : "no") + ": " + b);
  }
  away(); radio.nets = {{"OldNet", "oldpass1", 6000}}; int n = 0;
  radio.tick = [&] { if (radio.now >= 7000 && n++ == 0) esphome_retry(); };
  std::string b = save("NewNet", "WRONGpass", ""); result(!ok(b) && w->saves == 0, "retry", "wrong password while the old network comes back: " + b + " saved " + w->saved_ssid);
  away(); radio.nets = {}; radio.tick = [&] { if (radio.now >= 1000) { radio.linked = true; radio.linked_ssid = "OldNet"; } };
  b = save("NewNet", "WRONGpass", ""); result(!ok(b) && w->saves == 0, "retry", "an address held on the old network is no success: " + b);
  away(); radio.nets = {}; w->scanning = true; b = save("NewNet", "WRONGpass", ""); w->scanning = false;
  result(!ok(b) && w->has_sta() && w->sta_.ssid == "OldNet", "retry", "saved while ESPHome scans: the saved network is kept: '" + w->sta_.ssid + "'");
  away(); radio.nets = {}; w->scanning = true; radio.tick = [&] { if (radio.now >= 2000) w->scanning = false; }; b = save("NewNet", "WRONGpass", "");
  result(!ok(b) && w->has_sta() && w->sta_.ssid == "OldNet", "retry", "the scan ends during the wait: the saved network is put back: '" + w->sta_.ssid + "'");
  away(); radio.nets = {}; b = save("NewNet", "WRONGpass", "");
  result(w->has_sta() && w->sta_.ssid == "OldNet" && w->sta_.password == "oldpass1", "retry", "after a failed test the old network is tried again: '" + w->sta_.ssid + "'");
}

static void t_dns() {
  auto *d = new captive_portal::DNSServer; d->start({}); int sv[2]; socketpair(AF_UNIX, SOCK_DGRAM, 0, sv); socket::last->fd = sv[0];
  auto ask = [&](std::vector<uint8_t> q) { socket::last->sent.clear(); (void) !write(sv[1], q.data(), q.size()); d->process_next_request(); return socket::last->sent; };
  std::vector<uint8_t> q = {1,2,1,0,0,1,0,0,0,0,0,0, 1,'a',0, 0,1,0,1}; auto r = ask(q);
  result(r.size() == q.size() + 16 && r[11] == 0, "control", "plain A query: answer's record counts match its " + std::to_string(r.size()) + " bytes");
  auto e = q; e[11] = 1; for (uint8_t c : {0,0,41,16,0,0,0,0,0,0,0}) e.push_back(c); r = ask(e);
  result(r[11] == 0, "edge", "query with EDNS0: answer says " + std::to_string(r[11]) + " additional record(s) and carries none");
  srand(1); for (int i = 0; i < 300000; i++) { std::vector<uint8_t> f(1 + rand() % 220); for (auto &c : f) c = rand() % 4 ? rand() % 5 : rand(); if (f.size() > 12) { f[2] &= 1; f[4] = 0; f[5] = 1; } ask(f); }
  result(true, "edge", "300000 fuzzed DNS packets under ASan");
}

// The on-screen list, filled by d1001.yaml's own lambda. LVGL's dropdown makes a row of each line.
static std::vector<std::string> wifi_modal_scan_ssids; static std::string g_options; struct Dd { int obj; }; static Dd dd, *wifi_modal_ssid_dd = &dd;
static void lv_dropdown_set_options(int, const char *o) { g_options = o; }
static void fill_list() {
#include "list.inc"
}
struct Seen { std::string ssid; int rssi; };
static void t_dropdown() {
  auto run = [](std::vector<Seen> seen, const char *want, const char *kind) {
    auto &v = wifi::global_wifi_component->scan_result_; v.clear(); v.init(seen.size()); for (auto &e : seen) v.emplace_back(e.ssid.data(), e.ssid.size(), (int8_t) e.rssi, true);
    fill_list(); v.clear();
    std::vector<std::string> rows(1); for (char c : g_options) if (c == '\n') rows.emplace_back(); else rows.back() += c;
    size_t idx = 0; for (size_t i = 0; i < rows.size(); i++) if (rows[i].rfind(std::string(want) + "  (", 0) == 0) idx = i;
    std::string got = idx < wifi_modal_scan_ssids.size() ? wifi_modal_scan_ssids[idx] : "(the hidden-name field)";
    result(got == want && rows.size() - 1 == wifi_modal_scan_ssids.size(), kind, std::string("tap '") + rows[idx] + "' joins '" + got + "', " + std::to_string(rows.size()) + " rows for " + std::to_string(wifi_modal_scan_ssids.size()) + " networks and Other");
    for (auto &e : seen) if (std::find(wifi_modal_scan_ssids.begin(), wifi_modal_scan_ssids.end(), e.ssid) == wifi_modal_scan_ssids.end()) result(false, kind, "the exact name is kept for joining");
  };
  run({{"Cafe", -30}, {"Home", -50}, {"Evil", -55}}, "Home", "control"); run({{"Ca\nfe", -30}, {"Home", -50}, {"Evil", -55}}, "Home", "newline");
}

static void t_config_json() { reset(); auto &v = wifi::global_wifi_component->scan_result_; v.init(3); const char n[] = "<img src=x onerror=1>\"\\\n%s%n"; v.emplace_back(n, strlen(n), (int8_t) -40, true);
  AsyncWebServerRequest r; r.url = "/config.json"; portal()->handleRequest(&r); result(r.body.find("\\\"\\\\\\u000a%s%n") != std::string::npos, "edge", "hostile name stays inside its JSON string: " + r.body); v.clear(); }

// The httpd task reads the scan list while the main loop takes a finished scan (wifi_component_esp_idf.cpp:1246-1306, under ScanResultsLock).
static void t_scan_race() {
  auto *w = wifi::global_wifi_component; std::atomic<bool> stop{false};
  std::thread http([&] { for (int i = 0; i < 4000; i++) { AsyncWebServerRequest r; r.url = "/config.json"; portal()->handleRequest(&r); } stop = true; });
  while (!stop) { { wifi::ScanResultsLock lock(w); w->scan_result_.clear(); size_t wanted = 20; if (w->scan_result_.capacity() < wanted) w->scan_result_.try_init(wanted);
      for (int i = 0; i < 20; i++) w->scan_result_.emplace_back("a-network-name-past-18-ch", 25, (int8_t) -50, true); } std::this_thread::yield(); }
  http.join(); result(true, "scan-race", "4000 reads of the scan list while scans finish: no memory error");
}

// A change of server with the power cut after each write, in the change and again in the boot that
// follows. A key belongs to the server that issued it: neither the live identity nor a kept slot may
// ever hold it beside another server's address.
static std::string builtin_server, api_base; static bool ota_success_pending = false, ota_report_updated = false, image_by_ota = false; static std::string wake_reason;
// The install page's block (lxcfg), naming `block_url`; no such partition when it is empty.
static std::string block_url;
typedef int esp_partition_subtype_t; enum { ESP_PARTITION_TYPE_DATA = 1, ESP_PARTITION_SUBTYPE_DATA_OTA = 0, ESP_PARTITION_SUBTYPE_APP_OTA_MIN = 0x10 }; struct esp_partition_t { size_t size; const char *label = "ota_0"; int subtype = 0x10; size_t erase_size = 4096; };
// The update record (otadata): two sequence numbers, blank as a USB install leaves the second.
struct esp_ota_select_entry_t { uint32_t ota_seq; uint8_t seq_label[20]; uint32_t ota_state; uint32_t crc; };
static uint32_t record_seq[2] = {1, UINT32_MAX}; static bool record_unreadable = false; static int record_torn = -1; static const esp_partition_t record_part = {8192, "otadata"}; static esp_partition_t running_part = {4096};
static uint32_t bootloader_common_ota_select_crc(const esp_ota_select_entry_t *e) { return ~e->ota_seq; }
static const esp_partition_t *esp_partition_find_first(int, int subtype, const char *) { static const esp_partition_t part = {4096}; if (subtype == ESP_PARTITION_SUBTYPE_DATA_OTA) return &record_part; return block_url.empty() ? nullptr : &part; }
static esp_err_t esp_partition_read(const esp_partition_t *p, size_t at, void *out, size_t n) {
  if (p == &record_part) { if (record_unreadable) return ESP_FAIL; esp_ota_select_entry_t e = {record_seq[at / 4096]}; e.crc = bootloader_common_ota_select_crc(&e) + (record_torn == (int) (at / 4096)); memcpy(out, &e, n); return ESP_OK; }
  auto *b = (uint8_t *) out; size_t len = block_url.size(); memset(b, 0xFF, n); memcpy(b, "LXCFG1\0\0", 8); b[8] = (uint8_t) len; b[9] = 0; memcpy(b + 10, block_url.data(), len);
  uint32_t crc = luxtokens_portal::crc32_ieee((const uint8_t *) block_url.data(), len); for (int i = 0; i < 4; i++) b[10 + len + i] = (uint8_t) (crc >> (8 * i)); return ESP_OK; }
static void boot_picks_server() {
#include "boot_server.inc"
}
// The update state the bootloader left the running image in, as on_boot (priority 800) reads it.
enum esp_ota_img_states_t { ESP_OTA_IMG_NEW, ESP_OTA_IMG_PENDING_VERIFY, ESP_OTA_IMG_VALID, ESP_OTA_IMG_UNDEFINED }; static esp_ota_img_states_t image_state = ESP_OTA_IMG_VALID;
static const esp_partition_t *esp_ota_get_running_partition() { return &running_part; }
static const esp_partition_t *esp_ota_get_last_invalid_partition() { return nullptr; }
static esp_err_t esp_ota_get_state_partition(const esp_partition_t *, esp_ota_img_states_t *s) { *s = image_state; return ESP_OK; }
static void esp_ota_mark_app_valid_cancel_rollback() { image_state = ESP_OTA_IMG_VALID; } static void esp_register_shutdown_handler(void (*)()) {}
// A USB install blanks the record, and the bootloader writes number 1 for it.
static void usb_install(const std::string &builtin) { builtin_server = builtin; image_state = ESP_OTA_IMG_VALID; record_seq[0] = 1; record_seq[1] = UINT32_MAX; running_part.subtype = 0x10; }
static void boot() { ota_success_pending = ota_report_updated = image_by_ota = false; wake_reason = "";
  {
#include "boot_update.inc"
  }
  boot_picks_server(); }
static void esp_wifi_restore() {} struct Preferences { void reset() {} }; static Preferences preferences, *global_preferences = &preferences;
static void factory_reset() {
#include "factory_reset.inc"
}
static const std::string OLD = "https://old.example.com", NEW = "https://new.example.com";
static std::string issued_by(const std::string &server) { return server == OLD ? "key-old" : server == NEW ? "key-new" : "none"; }
static std::string id_of(const std::string &key) { return key.empty() ? "" : "id" + key.substr(3); }
static std::string slot(const char *field, const std::string &server) { return luxtokens_portal::slot_key(field, server); }
static void keep(const std::string &server, const std::string &id, const std::string &key, bool claimed = true) {
  lxkeys[slot("sv", server)] = server; lxkeys[slot("id", server)] = id; lxkeys[slot("ky", server)] = key; lxkeys[slot("cl", server)] = claimed ? "1" : "0"; }
static std::string mispaired() {
  if (!nvs["server_url"].empty() && !nvs["api_key"].empty() && nvs["api_key"] != issued_by(nvs["server_url"])) return "live: " + nvs["server_url"] + " with " + nvs["api_key"];
  if (!nvs["server_url"].empty() && !nvs["device_id"].empty() && nvs["device_id"] != id_of(issued_by(nvs["server_url"]))) return "live: " + nvs["server_url"] + " with " + nvs["device_id"];
  for (auto &s : luxwx_nvs::Kept().servers()) { std::string key = lxkeys[slot("ky", s)]; if (!key.empty() && key != issued_by(s)) return "kept: " + s + " with " + key; }
  return ""; }
static bool cut_after(int writes, const std::function<void()> &f) { nvs_writes_left = writes; bool cut = false; try { f(); } catch (PowerCut &) { cut = true; } nvs_writes_left = -1; return cut; }
static void blank() { reset(); radio.nets = {{"Home", "password1"}}; lxkeys.clear(); block_url = ""; }
static void on_old(bool claimed, bool new_kept) {
  blank(); nvs["server_url"] = OLD; nvs["device_id"] = "id-old"; nvs["api_key"] = "key-old"; nvs["claim_code"] = "ABC123"; nvs["claimed"] = claimed ? "1" : "0";
  keep(OLD, "id-old", "key-old", claimed); if (new_kept) keep(NEW, "id-new", "key-new"); }
struct Change { std::string what; std::function<void()> start, change; bool ends_on_new, new_kept, old_claimed, chosen; };
static void every_cut(const Change &c) {
  int bad = 0, points = 0; std::string first;
  auto look = [&](const std::string &when) { points++; std::string m = mispaired(); if (!m.empty() && bad++ == 0) first = when + ", " + m; };
  for (int a = 0;; a++) {
    bool cut = true;
    for (int b = 0;; b++) {
      c.start(); cut = cut_after(a, c.change); std::string when = "cut after write " + std::to_string(a); look(when);
      bool again = cut_after(b, boot_picks_server); when += " and boot write " + std::to_string(b); look(when);
      boot_picks_server(); look(when + ", then booted");
      // Where it ends: on one of the two servers, with that server's key and claim, held as chosen.
      bool moved = nvs["server_url"] == NEW; std::string key = moved ? (c.new_kept ? "key-new" : "") : "key-old"; bool claimed = moved ? c.new_kept : c.old_claimed;
      bool right = api_base == nvs["server_url"] && nvs["api_key"] == key && nvs["device_id"] == id_of(key) && (!moved || nvs["claim_code"].empty()) && lxkeys[slot("ky", OLD)] == "key-old" && (nvs["claimed"] == "1") == claimed && (!moved || !c.new_kept || lxkeys[slot("cl", NEW)] == "1") && (!moved || !c.chosen || nvs["server_set"] == "1");
      result(right && (moved || (cut && !c.ends_on_new)), "power cut", c.what + ", " + when + ": ends on " + nvs["server_url"] + " with key '" + nvs["api_key"] + "', claimed " + nvs["claimed"] + ", chosen " + nvs["server_set"]);
      if (!again) break;
    }
    if (!cut) { result(a > 0, "control", c.what + ": the change writes to flash"); break; }
  }
  result(bad == 0, "power cut", c.what + ": " + std::to_string(bad) + " of " + std::to_string(points) + " looks find a key beside another server, first " + first);
}
static void t_power_cuts() {
  for (bool kept : {false, true}) {
    std::string with = kept ? ", the new server's key kept" : ", the new server never seen";
    builtin_server = ""; every_cut({"a new server from the portal" + with, [=] { on_old(false, kept); }, [] { save("Home", "password1", NEW); }, false, kept, false, true});
    builtin_server = NEW; every_cut({"firmware built for another server" + with, [=] { on_old(true, kept); nvs["server_builtin"] = OLD; for (const char *f : {"sv", "id", "ky", "cl"}) lxkeys.erase(slot(f, OLD)); }, boot_picks_server, true, kept, true, false});
    for (std::string builtin : {std::string(), OLD, NEW}) for (bool legacy : {false, true}) {
      builtin_server = builtin;
      every_cut({"the install page's block, '" + builtin + "' built in" + (legacy ? ", a key of no known server held" : "") + with, [=] { on_old(true, kept); nvs.clear(); block_url = NEW;
        if (legacy) { nvs["device_id"] = "id-old"; nvs["api_key"] = "key-old"; nvs["claimed"] = "1"; } }, boot_picks_server, true, kept, true, true});
    }
  }
  // A factory reset cut between its erases: no server's key is back once the next boot has read the block.
  for (int a = 1;; a++) {
    builtin_server = ""; on_old(true, false); nvs["server_set"] = "1"; block_url = OLD; bool cut = cut_after(a, factory_reset); std::string held = nvs["api_key"];
    boot_picks_server(); result(nvs["api_key"].empty() || held == "key-old", "power cut", "a factory reset cut after erase " + std::to_string(a) + " brings back " + nvs["api_key"]);
    // The same on a display with another server built in, whose restart is the boot back from an update.
    builtin_server = NEW; on_old(true, false); nvs["server_builtin"] = NEW; cut_after(a, factory_reset); wake_reason = "ota_rollback"; boot_picks_server(); wake_reason = "";
    result(mispaired().empty(), "power cut", "a factory reset cut after erase " + std::to_string(a) + ", then a rollback: " + mispaired());
    if (!cut) { result(nvs["api_key"].empty(), "control", "a factory reset forgets the key"); break; }
  }
  for (int n = 0; n < 16; n++) {
    builtin_server = ""; on_old(true, false); nvs["server_set"] = "1"; block_url = OLD; nvs_fails_at = n; factory_reset(); nvs_fails_at = -1; boot_picks_server();
    result(nvs["api_key"].empty(), "failed write", "a factory reset with erase " + std::to_string(n) + " failing brings back " + nvs["api_key"]);
  }
  builtin_server = block_url = ""; result(nvs_iterators == 0, "power cut", std::to_string(nvs_iterators) + " flash iterators left open");
}

// A change of server with one flash write failing, or all of them: the display then registers with the
// server it is on when it holds no key, and boots again. No key is ever sent or kept for another server.
static void t_failed_writes() {
  struct Change { std::string what, builtin; std::function<void()> start, change; };
  for (bool kept : {false, true}) for (const Change &c : std::vector<Change>{
      {"a new server from the portal", "", [=] { on_old(false, kept); }, [] { save("Home", "password1", NEW); }},
      {"firmware built for another server", NEW, [=] { on_old(true, kept); nvs["server_builtin"] = OLD; }, [] {}},
      {"the install page's block over a key of no known server", "", [=] { on_old(true, kept); nvs.clear(); nvs["device_id"] = "id-old"; nvs["api_key"] = "key-old"; block_url = NEW; }, [] {}},
      {"a first boot with a server built in", NEW, [=] { blank(); if (kept) keep(NEW, "id-new", "key-new"); }, [] {}}})
    for (int n = -1; n < 20; n++) {
      builtin_server = c.builtin; c.start(); nvs_fails = n < 0; nvs_fails_at = n; c.change(); boot_picks_server(); nvs_fails = false; nvs_fails_at = -1;
      std::string when = c.what + (n < 0 ? ", every write failing" : ", write " + std::to_string(n) + " failing");
      result(nvs["api_key"].empty() || api_base.empty() || nvs["api_key"] == issued_by(api_base), "failed write", when + ": sends " + nvs["api_key"] + " to " + api_base);
      // One failed write leaves no display without a server or without the key kept for it.
      std::string own = api_base == NEW ? (kept ? "key-new" : "") : "key-old";
      result(n < 0 || (!api_base.empty() && (nvs["api_key"] == own || c.what[0] == 't')), "failed write", when + ": on '" + api_base + "' with '" + nvs["api_key"] + "'");
      if (nvs["api_key"].empty() && !api_base.empty()) { nvs["device_id"] = id_of(issued_by(api_base)); nvs["api_key"] = issued_by(api_base); luxwx_nvs::Live live; luxwx_nvs::Kept k; luxtokens_portal::remember(live, k, api_base); }
      boot_picks_server(); std::string m = mispaired(); result(m.empty() && (n < 0 || n > 15 ? true : !api_base.empty()), "failed write", when + ", then registered and booted: on '" + api_base + "', " + m);
      boot_picks_server(); result(c.builtin != NEW || api_base == NEW, "failed write", when + ", booted again: still on " + api_base + ", not the image's server");
    }
  builtin_server = block_url = "";
}

// An image built for another server comes over the air, and the display goes back to its old image: it stays
// on its server, whichever image runs.
static void t_rollback() {
  for (const std::string &running : {OLD, NEW}) for (bool back : {false, true}) {
    std::string offered = running == OLD ? NEW : OLD;
    on_old(true, false); nvs["server_builtin"] = running; builtin_server = offered; ota_success_pending = image_by_ota = true; boot_picks_server(); ota_success_pending = false;
    if (back) { image_by_ota = false; builtin_server = running; wake_reason = "ota_rollback"; boot_picks_server(); wake_reason = ""; }
    boot_picks_server(); image_by_ota = false; result(api_base == OLD && nvs["api_key"] == "key-old" && nvs["claimed"] == "1", back ? "rollback" : "control", "an image built for " + offered + " over one built for " + running + (back ? ", rolled back" : "") + ": on " + api_base + " with '" + nvs["api_key"] + "'");
  }
  builtin_server = "";
}

// An update built for another server never moves the display, at any boot, whatever state its bootloader leaves it
// in (one that cannot roll back says NEW, an image built before rollback was on wrote UNDEFINED), through a power cut
// or a failed write at any point. The same build installed over USB does move it.
static void t_update_stays() {
  auto stays = [](const std::string &what) { result(api_base == OLD && nvs["server_url"] == OLD && nvs["api_key"] == "key-old" && nvs["device_id"] == "id-old" && nvs["claimed"] == "1", "update", what + ": on " + api_base + " with '" + nvs["api_key"] + "', claimed " + nvs["claimed"]); };
  const uint32_t BLANK = UINT32_MAX;
  for (auto state : {ESP_OTA_IMG_NEW, ESP_OTA_IMG_UNDEFINED, ESP_OTA_IMG_PENDING_VERIFY}) for (const std::string &running : {OLD, std::string()}) for (bool first : {true, false}) {
    // The first update after a USB install goes to slot 1 as number 2, the next to slot 0 as number 3.
    auto image = [&](const std::string &builtin, esp_ota_img_states_t st) { builtin_server = builtin; image_state = st; record_seq[0] = first ? 1 : 3; record_seq[1] = 2; running_part.subtype = first ? 0x11 : 0x10; };
    auto update = [&] { on_old(true, true); nvs["server_builtin"] = running; image(NEW, state); };
    std::string over = std::string(first ? "the first" : "a later") + " update, state " + std::to_string(state) + ", built for another server over one built for '" + running + "'";
    update(); boot(); stays(over); image(NEW, ESP_OTA_IMG_VALID); boot(); stays(over + ", booted again");
    for (int a = 0;; a++) { update(); bool cut = cut_after(a, boot); boot(); stays(over + ", cut after write " + std::to_string(a)); if (!cut) { result(a > 0, "control", over + ": the boot writes to flash"); break; } }
    for (int n = -1; n < 12; n++) { update(); nvs_fails = n < 0; nvs_fails_at = n; boot(); nvs_fails = false; nvs_fails_at = -1; std::string when = over + (n < 0 ? ", every write failing" : ", write " + std::to_string(n) + " failing"); stays(when); image(NEW, ESP_OTA_IMG_VALID); boot(); stays(when + ", booted again"); }
    update(); boot(); image(NEW, ESP_OTA_IMG_VALID); record_unreadable = true; boot(); record_unreadable = false; stays(over + ", the update record unreadable at a later boot"); boot(); stays(over + ", readable again");
    // Its entry lost to a power cut while it was marked valid: the image before it runs again.
    update(); boot(); image(running, ESP_OTA_IMG_VALID); record_seq[first ? 1 : 0] = BLANK; running_part.subtype = first ? 0x10 : 0x11; boot(); stays(over + ", back on the image before it");
    update(); boot(); usb_install(NEW); boot(); result(api_base == NEW && nvs["api_key"] == "key-new", "USB install", over + ", then the same build over USB: on " + api_base + " with '" + nvs["api_key"] + "'");
  }
  // An entry torn by a power cut says nothing: the USB install in slot 0 moves the display.
  on_old(true, true); nvs["server_builtin"] = OLD; usb_install(NEW); record_seq[1] = 3; record_torn = 1; boot(); record_torn = -1; result(api_base == NEW, "USB install", "with a torn entry beside its own: on " + api_base);
  // A key with no server beside it is nobody's: it is not sent to the server of an image that came over the air.
  for (auto state : {ESP_OTA_IMG_VALID, ESP_OTA_IMG_NEW, ESP_OTA_IMG_PENDING_VERIFY}) {
    blank(); nvs["device_id"] = "id-old"; nvs["api_key"] = "key-old"; usb_install(NEW); record_seq[1] = 2; running_part.subtype = 0x11; image_state = state; boot();
    result(api_base == NEW && nvs["api_key"].empty() && nvs["device_id"].empty(), "update", "a key with no server, state " + std::to_string(state) + ": '" + nvs["api_key"] + "' goes to " + api_base); }
  usb_install("");
}

// An address typed or built in with capitals names the server its lower-case form does.
static void t_capitals() {
  on_old(true, false); nvs["server_set"] = "1"; std::string b = save("Home", "password1", "HTTPS://Old.Example.com/");
  result(ok(b) && nvs["server_url"] == OLD && nvs["api_key"] == "key-old", "capitals", "a claimed display's own server typed with capitals is no change: " + b);
  on_old(false, false); save("Home", "password1", "https://New.Example.com"); result(nvs["server_url"] == NEW, "capitals", "the portal keeps " + nvs["server_url"]);
  on_old(true, false); nvs["server_url"] = "https://Old.Example.com"; nvs["server_set"] = "1"; boot_picks_server();
  result(api_base == OLD && nvs["server_url"] == OLD && nvs["api_key"] == "key-old" && nvs["claimed"] == "1", "capitals", "an address held with capitals: boots on " + api_base + " with '" + nvs["api_key"] + "'");
  on_old(true, false); nvs["server_builtin"] = NEW; builtin_server = "https://Old.Example.com"; boot_picks_server();
  result(api_base == OLD && nvs["api_key"] == "key-old", "capitals", "the display's own server built in with capitals: boots on " + api_base + " with '" + nvs["api_key"] + "'");
  blank(); keep("https://Old.Example.com", "id-old", "key-old"); boot_picks_server();
  result(api_base == OLD && nvs["api_key"] == "key-old" && nvs["claimed"] == "1", "capitals", "a wiped display takes back the key kept under capitals: on " + api_base + " with '" + nvs["api_key"] + "'");
  builtin_server = "";
}

int main(int c, char **v) { (void) v; if (c > 1) { t_scan_race(); return 0; } t_lengths(); t_password_shown(); t_default_pin(); t_retry_clobbers(); t_dropdown(); t_config_json(); t_dns(); t_power_cuts(); t_failed_writes(); t_rollback(); t_update_stays(); t_capitals();
  if (failures) { printf("portal: %d failed\n", failures); return 1; } printf("portal: all passed\n"); return 0; }
