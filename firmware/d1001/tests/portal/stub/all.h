// Minimal stand-ins for ESPHome and ESP-IDF, for captive_portal.cpp, dns_server_esp32_idf.cpp and the
// YAML's WiFi lambdas (run.sh). vTaskDelay moves the radio's clock and runs the main loop's deferred work.
#pragma once
#include <cstdint>
#include <cstdio>
#include <cstdarg>
#include <cstring>
#include <cstdlib>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>
#include <new>
#include <initializer_list>
#include <type_traits>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <errno.h>
#define PROGMEM
#define ESPHOME_F(x) x
#define HTTP_GET 1
#define HTTP_POST 3
#define ESPHOME_ABORT_WITH_REASON(x) abort()
inline std::string g_log;
inline void slog(const char *tag, const char *f, ...) { char b[1024]; va_list a; va_start(a, f); vsnprintf(b, sizeof b, f, a); va_end(a); g_log += std::string("[") + tag + "] " + b + "\n"; }
#define ESP_LOGE(t, ...) slog(t, __VA_ARGS__)
#define ESP_LOGW(t, ...) slog(t, __VA_ARGS__)
#define ESP_LOGI(t, ...) slog(t, __VA_ARGS__)
#define ESP_LOGCONFIG(t, ...) slog(t, __VA_ARGS__)
// ---- IDF. Layout of wifi_sta_config_t's first fields as esp_wifi_types_generic.h: ssid[32], password[64].
typedef int esp_err_t;
enum { ESP_OK = 0, ESP_FAIL = -1, ESP_ERR_NVS_NOT_FOUND = 0x1102, ESP_ERR_NVS_INVALID_LENGTH = 0x110c, ESP_ERR_NVS_NO_FREE_PAGES = 0x110d, ESP_ERR_NVS_NEW_VERSION_FOUND = 0x1110 };
#define ESP_ERROR_CHECK(x) (void) (x)
inline const char *esp_err_to_name(esp_err_t) { return "err"; }
typedef enum { WIFI_MODE_NULL, WIFI_MODE_STA, WIFI_MODE_AP, WIFI_MODE_APSTA } wifi_mode_t;
typedef enum { WIFI_IF_STA, WIFI_IF_AP } wifi_interface_t;
enum { WIFI_AUTH_OPEN = 0, WIFI_AUTH_WPA2_PSK = 3 };
enum { WIFI_SCAN_TYPE_ACTIVE, WIFI_SCAN_TYPE_PASSIVE };
struct wifi_sta_config_t { uint8_t ssid[32]; uint8_t password[64]; int scan_method; bool bssid_set; uint8_t bssid[6]; uint8_t channel; };
struct wifi_ap_config_t { uint8_t ssid[32]; uint8_t password[64]; uint8_t ssid_len; uint8_t channel; int authmode; };
union wifi_config_t { wifi_ap_config_t ap; wifi_sta_config_t sta; };
struct wifi_scan_config_t { uint8_t *ssid, *bssid; uint8_t channel; bool show_hidden; int scan_type; struct { struct { uint32_t min, max; } active; uint32_t passive; } scan_time; };
struct wifi_ap_record_t { uint8_t ssid[33]; int8_t rssi; };
struct esp_ip4_addr_t { uint32_t addr; };
struct ip4_addr_t { uint32_t addr; };
struct esp_netif_ip_info_t { esp_ip4_addr_t ip, netmask, gw; };
struct esp_netif_t {};
#define IPSTR "%x"
#define IP2STR(p) (p)->addr
#define pdMS_TO_TICKS(x) (x)
#define ESP_MAC_BASE 0
// the radio: a list of real networks, the STA config, and a clock that vTaskDelay moves
struct Net { std::string ssid, psk; uint64_t up_at_ms = 0; };
struct Radio { wifi_mode_t mode = WIFI_MODE_AP; wifi_config_t sta{}, ap{}; std::vector<Net> nets; bool linked = false; uint64_t now = 0;
  std::function<void()> tick; std::string linked_ssid; bool restarted = false; };
inline Radio radio;
inline std::string field(const uint8_t *p, size_t n) { return std::string((const char *) p, strnlen((const char *) p, n)); }  // the driver's own bounded read
inline esp_err_t esp_wifi_get_mode(wifi_mode_t *m) { *m = radio.mode; return ESP_OK; }
inline esp_err_t esp_wifi_set_mode(wifi_mode_t m) { radio.mode = m; return ESP_OK; }
inline esp_err_t esp_wifi_get_config(wifi_interface_t i, wifi_config_t *c) { *c = i == WIFI_IF_STA ? radio.sta : radio.ap; return ESP_OK; }
inline esp_err_t esp_wifi_set_config(wifi_interface_t i, wifi_config_t *c) { (i == WIFI_IF_STA ? radio.sta : radio.ap) = *c; return ESP_OK; }
inline uint64_t g_join_ms = 0; inline bool g_pending = false, g_error = false; inline uint64_t g_started = 0;
inline bool match(std::string &s) { s = field(radio.sta.sta.ssid, 32); std::string p = field(radio.sta.sta.password, 64);
  for (auto &n : radio.nets) if (n.up_at_ms <= radio.now && n.ssid == s && n.psk == p) return true; return false; }
inline esp_err_t esp_wifi_disconnect() { if (radio.linked || g_pending) g_error = true; radio.linked = false; g_pending = false; return ESP_OK; }
inline void radio_step() { if (!g_pending || radio.now - g_started < g_join_ms) return; g_pending = false; std::string s; if (match(s)) { radio.linked = true; radio.linked_ssid = s; } else g_error = true; }
inline esp_err_t esp_wifi_connect() { if (radio.linked || g_pending) return ESP_OK; g_pending = true; g_started = radio.now; radio_step(); return ESP_OK; }
inline esp_err_t esp_wifi_scan_start(const wifi_scan_config_t *, bool) { return ESP_OK; }
inline std::function<void()> g_main_loop;
inline void vTaskDelay(int ms) { radio.now += ms; if (g_main_loop) g_main_loop(); radio_step(); if (radio.tick) radio.tick(); }
inline esp_err_t esp_wifi_sta_get_ap_info(wifi_ap_record_t *r) { if (!radio.linked) return ESP_FAIL; memset(r, 0, sizeof *r); memcpy(r->ssid, radio.linked_ssid.data(), radio.linked_ssid.size()); return ESP_OK; }
inline bool g_random_on = false; inline void bootloader_random_enable() { g_random_on = true; } inline void bootloader_random_disable() { g_random_on = false; }
inline uint32_t esp_random() { static uint32_t n = 3; return g_random_on ? n = n * 7 + 1 : 0; }  // no source: all zeros here
inline esp_netif_t g_netif;
inline esp_netif_t *esp_netif_get_handle_from_ifkey(const char *) { return &g_netif; }
inline esp_err_t esp_netif_get_ip_info(esp_netif_t *, esp_netif_ip_info_t *i) { i->ip.addr = radio.linked ? 0x0a00000a : 0; return ESP_OK; }
inline void esp_read_mac(uint8_t *m, int) { const uint8_t v[6] = {1,2,3,4,0xAB,0xCD}; memcpy(m, v, 6); }
inline void esp_restart() { radio.restarted = true; }
inline void delay(int) {}
// ---- NVS
typedef int nvs_handle_t; enum nvs_open_mode_t { NVS_READONLY, NVS_READWRITE };
// NVS's own partition (handle 1) and the kept keys' (handle 2). A number is kept as its digits.
inline std::map<std::string, std::string> nvs, lxkeys;
inline std::map<std::string, std::string> &nvs_of(nvs_handle_t h) { return h == 2 ? lxkeys : nvs; }
// The power goes once `nvs_writes_left` more writes have reached flash (-1: it stays on).
struct PowerCut {};
inline int nvs_writes_left = -1;
// One write fails and leaves flash as it was: the one after `nvs_fails_at` more (-1: none), or every one.
inline int nvs_fails_at = -1; inline bool nvs_fails = false;
inline esp_err_t nvs_write() { if (nvs_writes_left == 0) throw PowerCut(); if (nvs_writes_left > 0) nvs_writes_left--;
  if (nvs_fails_at >= 0 && nvs_fails_at-- == 0) return ESP_FAIL; return nvs_fails ? ESP_FAIL : ESP_OK; }
inline esp_err_t nvs_open(const char *, int, nvs_handle_t *h) { *h = 1; return ESP_OK; }
inline esp_err_t nvs_open_from_partition(const char *part, const char *, int, nvs_handle_t *h) { *h = 2; return std::string(part) == "lxkeys" ? ESP_OK : ESP_FAIL; }
inline esp_err_t nvs_flash_init() { return ESP_OK; } inline esp_err_t nvs_flash_erase() { nvs.clear(); return ESP_OK; }
inline esp_err_t nvs_flash_init_partition(const char *) { return ESP_OK; } inline esp_err_t nvs_flash_erase_partition(const char *) { lxkeys.clear(); return ESP_OK; }
// Item by item, as ESP-IDF does: the address before the key, the order that matters here.
inline esp_err_t nvs_erase_all(nvs_handle_t h) { auto &m = nvs_of(h); while (!m.empty()) { if (nvs_write() != ESP_OK) return ESP_FAIL; m.erase(std::prev(m.end())); } return ESP_OK; }
// The iterator over a partition's strings: found and moved on by nvs_entry_find and nvs_entry_next, which
// free it and null it at the end, as ESP-IDF 5 does.
enum nvs_type_t { NVS_TYPE_U8 = 0x01, NVS_TYPE_STR = 0x21 }; struct nvs_entry_info_t { char namespace_name[16]; char key[16]; nvs_type_t type; };
struct nvs_it { std::vector<std::string> keys; size_t at; }; typedef nvs_it *nvs_iterator_t; inline int nvs_iterators = 0;
inline void nvs_release_iterator(nvs_iterator_t it) { if (it) nvs_iterators--; delete it; }
inline esp_err_t nvs_entry_find(const char *part, const char *, nvs_type_t type, nvs_iterator_t *it) { *it = nullptr; std::vector<std::string> keys;
  if (std::string(part) == "lxkeys" && type == NVS_TYPE_STR) for (auto &e : lxkeys) if (e.first.rfind("cl_", 0) != 0) keys.push_back(e.first);
  if (keys.empty()) return ESP_ERR_NVS_NOT_FOUND; nvs_iterators++; *it = new nvs_it{keys, 0}; return ESP_OK; }
inline esp_err_t nvs_entry_next(nvs_iterator_t *it) { if (++(*it)->at < (*it)->keys.size()) return ESP_OK; nvs_release_iterator(*it); *it = nullptr; return ESP_ERR_NVS_NOT_FOUND; }
inline esp_err_t nvs_entry_info(nvs_iterator_t it, nvs_entry_info_t *o) { snprintf(o->key, sizeof o->key, "%s", it->keys[it->at].c_str()); o->type = NVS_TYPE_STR; return ESP_OK; }
inline void nvs_close(nvs_handle_t) {}
inline esp_err_t nvs_commit(nvs_handle_t) { return ESP_OK; }
inline esp_err_t nvs_get_str(nvs_handle_t h, const char *k, char *o, size_t *l) { auto &m = nvs_of(h); auto it = m.find(k); if (it == m.end()) return ESP_ERR_NVS_NOT_FOUND;
  if (!o) { *l = it->second.size() + 1; return ESP_OK; } if (*l < it->second.size() + 1) return ESP_FAIL; memcpy(o, it->second.c_str(), it->second.size() + 1); *l = it->second.size() + 1; return ESP_OK; }
inline esp_err_t nvs_set_str(nvs_handle_t h, const char *k, const char *v) { if (nvs_write() != ESP_OK) return ESP_FAIL; nvs_of(h)[k] = v; return ESP_OK; }
inline esp_err_t nvs_get_u32(nvs_handle_t h, const char *k, uint32_t *v) { auto &m = nvs_of(h); auto it = m.find(k); if (it == m.end()) return ESP_ERR_NVS_NOT_FOUND; *v = (uint32_t) atoi(it->second.c_str()); return ESP_OK; }
inline esp_err_t nvs_get_u8(nvs_handle_t h, const char *k, uint8_t *v) { uint32_t n; esp_err_t e = nvs_get_u32(h, k, &n); if (e == ESP_OK) *v = (uint8_t) n; return e; }
inline esp_err_t nvs_set_u32(nvs_handle_t h, const char *k, uint32_t v) { if (nvs_write() != ESP_OK) return ESP_FAIL; nvs_of(h)[k] = std::to_string(v); return ESP_OK; }
inline esp_err_t nvs_set_u8(nvs_handle_t h, const char *k, uint8_t v) { return nvs_set_u32(h, k, v); }
inline esp_err_t nvs_erase_key(nvs_handle_t h, const char *k) { if (nvs_write() != ESP_OK) return ESP_FAIL; nvs_of(h).erase(k); return ESP_OK; }
// ---- ESPHome
namespace esphome {
struct StringRef { const char *p; size_t n; StringRef(const char *a, size_t b) : p(a), n(b) {} const char *c_str() const { return p; } size_t size() const { return n; }
  operator std::string() const { return std::string(p, n); } bool operator==(const char *o) const { return std::string(p, n) == o; } };
#include "fixedvector.inc"
namespace setup_priority { const float WIFI = 250, HARDWARE = 800; }
struct Component { virtual ~Component() = default; virtual void setup() {} virtual void loop() {} virtual void dump_config() {} virtual float get_setup_priority() const { return 0; }
  void disable_loop() {} void enable_loop() {} std::vector<std::function<void()>> deferred; void defer(std::function<void()> f) { deferred.push_back(f); }
  void run_deferred() { auto d = deferred; deferred.clear(); for (auto &f : d) f(); } };
struct Application { std::string name = "luxtokens_d1001-abcdef"; const std::string &get_name() { return name; } };
inline Application App;
inline const char *get_mac_address_pretty_into_buffer(char *b) { strcpy(b, "01:02:03:04:AB:CD"); return b; }
struct AsyncWebServerResponse { void addHeader(const char *, const char *) {} };
struct AsyncResponseStream : AsyncWebServerResponse { std::string s; void print(const char *c) { s += c; }
  void printf(const char *f, ...) { va_list a; va_start(a, f); int n = vsnprintf(nullptr, 0, f, a); va_end(a); std::string t(n + 1, 0); va_start(a, f); vsnprintf(&t[0], n + 1, f, a); va_end(a); t.resize(n); s += t; } };
struct AsyncWebServerRequest { static constexpr size_t URL_BUF_SIZE = 513; std::string url; std::map<std::string, std::string> args; std::string body; AsyncResponseStream st; AsyncWebServerResponse r;
  AsyncResponseStream *beginResponseStream(const char *) { return &st; } AsyncWebServerResponse *beginResponse(int, const char *, const uint8_t *, size_t) { return &r; }
  void send(AsyncWebServerResponse *x) { if (x == &st) body = st.s; } void send(int, const char *, const char *b) { body = b; }
  std::string arg(const char *n) { return args[n]; } int method() { return HTTP_GET; } StringRef url_to(char *b) { strcpy(b, url.c_str()); return {b, url.size()}; } };
struct AsyncWebHandler { virtual ~AsyncWebHandler() = default; virtual bool canHandle(AsyncWebServerRequest *) const { return true; } virtual void handleRequest(AsyncWebServerRequest *) {} };
namespace web_server_base { struct WebServerBase { void init() {} void deinit() {} void add_handler(AsyncWebHandler *) {} }; }
namespace network { struct IPAddress { uint32_t a = 0x0104a8c0; operator ip4_addr_t() const { return {a}; } }; }
namespace socket {
struct Socket { std::vector<uint8_t> sent; int fd = -1; bool ready() { return true; } int get_fd() { return fd; } int setsockopt(int, int, const void *, socklen_t) { return 0; }
  int bind(sockaddr *, socklen_t) { return 0; } void close() {} ssize_t sendto(const void *b, size_t n, int, sockaddr *, socklen_t) { sent.assign((const uint8_t *) b, (const uint8_t *) b + n); return n; } };
inline Socket *last = nullptr;
inline std::unique_ptr<Socket> socket_ip_loop_monitored(int, int) { auto s = std::make_unique<Socket>(); last = s.get(); return s; }
inline socklen_t set_sockaddr_any(sockaddr *, socklen_t n, uint16_t) { return n; }
}
namespace wifi {
// CompactString as wifi_component.h:237 (18 inline, heap past that)
struct CompactString { char in[19]; char *h = nullptr; size_t n; CompactString(const char *s, size_t l) : n(l) { char *d = in; if (l > 18) d = h = new char[l + 1]; memcpy(d, s, l); d[l] = 0; }
  CompactString(const CompactString &o) : CompactString(o.c_str(), o.n) {} ~CompactString() { delete[] h; } const char *c_str() const { return h ? h : in; } StringRef ref() const { return {c_str(), n}; } };
struct WiFiScanResult { CompactString ssid_; int8_t rssi; bool auth; WiFiScanResult(const char *s, size_t n, int8_t r, bool a) : ssid_(s, n), rssi(r), auth(a) {}
  StringRef get_ssid() const { return ssid_.ref(); } int get_rssi() const { return rssi; } bool get_with_auth() const { return auth; } bool get_is_hidden() const { return ssid_.n == 0; } };
struct WiFiAP { std::string ssid, password; std::string get_ssid() const { return ssid; } void set_password(const std::string &p) { password = p; } };
struct WiFiComponent { WiFiAP ap_{"luxtokens-Setup", "00000000"}, sta_; WiFiAP get_ap() { return ap_; } void set_ap(const WiFiAP &a) { ap_ = a; }
  bool scanning = false; WiFiAP get_sta() const { return scanning ? WiFiAP{} : sta_; }  // get_selected_sta_(): none while it scans
  void clear_sta() { sta = false; sta_ = {}; } void set_sta(const WiFiAP &a) { sta = true; sta_ = a; }
  bool connected = false, sta = false; bool is_connected() const { return connected; } bool has_sta() const { return sta; } FixedVector<WiFiScanResult> scan_result_; std::mutex scan_result_lock_; std::string saved_ssid, saved_psk; int saves = 0;
  const FixedVector<WiFiScanResult> &get_scan_result() const { return scan_result_; } network::IPAddress wifi_soft_ap_ip() { return {}; }
  // wifi_component.cpp:1274: save.ssid[33], save.password[65]
  void save_wifi_sta(const std::string &s, const std::string &p) { saved_ssid = s.substr(0, 32); saved_psk = p.substr(0, 64); saves++; } };
inline WiFiComponent *global_wifi_component = new WiFiComponent;
#ifdef USE_WIFI_SCAN_RESULTS_LOCK
struct ScanResultsLock { std::lock_guard<std::mutex> g; ScanResultsLock(WiFiComponent *p) : g(p->scan_result_lock_) {} };
#else
struct ScanResultsLock { ScanResultsLock(WiFiComponent *) {} };  // wifi_component.h:1252-1254
#endif
}
using std::make_unique;
}
