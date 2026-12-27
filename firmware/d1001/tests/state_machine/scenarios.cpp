// The real scripts of base-d1001.yaml (gen.py) on ESPHome's own Action/Script/Scheduler/App code,
// with a virtual clock: hours of the display's life in a second. argv[1] names the scenario; the shims
// below stand for the hardware, the network and the scripts not under test. Built and run by run.sh.
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <string>
#include <sys/time.h>
#include <unistd.h>
#include <time.h>
#include <vector>
#include <ArduinoJson.h>
#include "esphome/core/application.h"
#include "esphome/core/automation.h"
#include "esphome/core/base_automation.h"
#include "esphome/components/script/script.h"
#include "components/luxwx_captive_portal/portal_input.h"
#include "common/d1001/ota_confirm.h"
#include "common/d1001/rotation.h"
#include "common/d1001/wake.h"
#include "common/d1001/config_version.h"
#include "common/d1001/usage_format.h"

using namespace esphome;

// ---- the clock (replaces components/host/hal.cpp and wake_host.cpp)
static uint64_t vt = 1000;
namespace esphome {
uint32_t millis() { return (uint32_t) vt; }
uint64_t millis_64() { return vt; }
uint32_t micros() { return (uint32_t) (vt * 1000); }
void delay(uint32_t ms) { vt += ms; }
void delayMicroseconds(uint32_t) {}
void arch_restart() { printf("restart\n"); _exit(0); }
uint32_t arch_get_cpu_cycle_count() { return 0; }
std::atomic<uint8_t> g_wake_requested{0};
namespace internal {
int g_wake_socket_fd = -1;
fd_set g_read_fds{};
void wakeable_delay(uint32_t ms) { vt += ms ? ms : 1; }
}  // namespace internal
void wake_scheduler_threadsafe() {}
void wake_setup() {}
Mutex::Mutex() {}
Mutex::~Mutex() {}
void Mutex::lock() {}
void Mutex::unlock() {}
bool random_bytes(uint8_t *, size_t) { return true; }
void get_mac_address_raw(uint8_t *) {}
void wake_loop_threadsafe() {}
void esp_log_printf_(int, const char *, int, const char *, ...) {}
}  // namespace esphome

static bool verbose = true;
static std::vector<uint64_t> cycles; static uint64_t claimed_seen = 0; static int refused = 0;
static void note(const char *f, ...) {
  if (strstr(f, "OPERATIONAL: Starting")) cycles.push_back(vt);
  if (strstr(f, "Claimed! Trans")) claimed_seen = vt;
  if (!verbose) return;
  va_list a; va_start(a, f);
  printf("  [%6.0f s] ", vt / 1000.0); vprintf(f, a); printf("\n");
  va_end(a);
}
#undef ESP_LOGI
#undef ESP_LOGW
#undef ESP_LOGE
#undef ESP_LOGD
#define ESP_LOGI(tag, ...) note(__VA_ARGS__)
#define ESP_LOGW(tag, ...) note(__VA_ARGS__)
#define ESP_LOGE(tag, ...) note(__VA_ARGS__)
#define ESP_LOGD(tag, ...) do {} while (0)

// ---- scenario knobs
static uint64_t wifi_up_at = 0;      // ms: WiFi joined from then on
static uint64_t ntp_after_wifi = 2000;  // SNTP answers this long after WiFi joins
static bool clock_kept = false;      // system time kept over a software restart
static uint64_t register_ok_at = 0;  // the server registers from then on
static uint64_t claimed_at = ~0ull;  // the owner enters the code
static float battery = 4.0f;
static bool usb = true;
static bool clock_set = false; static bool improv = false; static uint64_t last_conn = 0; static bool no_server = false;
static int polls = 0, registers = 0, configs = 0, overviews = 0, telemetries = 0;
static bool wifi_up() { return vt >= wifi_up_at; }

// ---- flash
namespace luxwx_nvs {
static std::map<std::string, std::string> S, KS;
static std::map<std::string, uint32_t> U, KU;
bool init() { return true; }
std::string read_string(const char *k) { return S[k]; }
bool write_string(const char *k, const std::string &v) { S[k] = v; return true; }
uint8_t read_u8(const char *k) { return (uint8_t) U[k]; }
bool write_u8(const char *k, uint8_t v) { U[k] = v; return true; }
uint32_t read_u32(const char *k) { return U[k]; }
bool write_u32(const char *k, uint32_t v) { U[k] = v; return true; }
struct Live {
  std::string str(const char *k) { return read_string(k); }
  void put_str(const char *k, const std::string &v) { write_string(k, v); }
  uint8_t u8(const char *k) { return read_u8(k); }
  void put_u8(const char *k, uint8_t v) { write_u8(k, v); }
};
struct Kept {
  std::string str(const char *k) { return KS[k]; }
  void put_str(const char *k, const std::string &v) { KS[k] = v; }
  uint8_t u8(const char *k) { return (uint8_t) KU[k]; }
  void put_u8(const char *k, uint8_t v) { KU[k] = v; }
  std::vector<std::string> servers() {
    std::vector<std::string> out;
    for (auto &e : KS) if (e.first.rfind("sv_", 0) == 0 && !e.second.empty()) out.push_back(e.second);
    return out;
  }
};
}  // namespace luxwx_nvs

// ---- ESP-IDF
typedef int esp_err_t;
#define ESP_OK 0
struct esp_partition_t { size_t size; };
typedef int esp_partition_subtype_t;
#define ESP_PARTITION_TYPE_DATA 1
static const esp_partition_t *esp_partition_find_first(int, int, const char *) { return nullptr; }
static int esp_partition_read(const esp_partition_t *, int, void *, size_t) { return 1; }
static uint32_t esp_random() { return 4; }
#define ESP_MAC_BASE 0
static int esp_read_mac(uint8_t *m, int) { memset(m, 0xAB, 6); return 0; }
struct wifi_config_t { struct { uint8_t ssid[32]; } sta; struct { uint8_t password[64]; int authmode; } ap; };
#define WIFI_IF_STA 0
#define WIFI_IF_AP 1
#define WIFI_AUTH_WPA2_PSK 3
#define WIFI_SCAN_TYPE_ACTIVE 1
static int esp_wifi_get_config(int, wifi_config_t *c) { memset(c, 0, sizeof *c); if (!improv || wifi_up()) strcpy((char *) c->sta.ssid, "home"); return 0; }
static int esp_wifi_set_config(int, wifi_config_t *) { return 0; }
struct wifi_scan_config_t { bool show_hidden; int scan_type; struct { struct { int min, max; } active; } scan_time; };
struct wifi_ap_record_t { uint8_t ssid[33]; int rssi; };
static int esp_wifi_scan_start(wifi_scan_config_t *, bool) { return 0; }
static void esp_wifi_scan_get_ap_num(uint16_t *n) { *n = 0; }
static void esp_wifi_scan_get_ap_records(uint16_t *, wifi_ap_record_t *) {}
static const char *esp_err_to_name(int) { return "err"; }
static void esp_ota_mark_app_valid_cancel_rollback() {}
static void esp_restart() { note("esp_restart"); printf("RESTART at %.0f s\n", vt / 1000.0); fflush(stdout); _exit(0); }

// ---- ESPHome components
namespace esphome::wifi {
struct W {
  bool is_connected() { return wifi_up(); }
  bool has_sta() { return !improv || wifi_up(); }
  void set_keep_scan_results(bool) {}
};
static W w;
static W *global_wifi_component = &w;
}  // namespace esphome::wifi
namespace esphome::http_request {
struct Header { std::string name, value; };
struct Container {
  int status_code; size_t content_length; std::string body; size_t at = 0;
  int read(uint8_t *b, size_t n) { size_t k = std::min(n, body.size() - at); memcpy(b, body.data() + at, k); at += k; return (int) k; }
  void end() {}
};
}  // namespace esphome::http_request
using Resp = std::shared_ptr<esphome::http_request::Container>;
static Resp answer(int s, std::string b) {
  auto r = std::make_shared<esphome::http_request::Container>();
  r->status_code = s; r->body = b; r->content_length = b.size();
  return r;
}
struct Http {
  Resp get(const std::string &, const std::vector<esphome::http_request::Header> &) {
    polls++;
    vt += 200;
    if (!wifi_up()) return nullptr;
    if (vt >= claimed_at) return answer(200, R"({"data":{"status":"active","name":"Desk","server_time_utc":"2026-12-22T10:00:00Z"}})");
    return answer(200, R"({"data":{"status":"unclaimed","claim_code":"ABC234","server_time_utc":"2026-12-22T10:00:00Z"}})");
  }
  Resp post(const std::string &, const std::string &, const std::vector<esphome::http_request::Header> &) {
    registers++;
    vt += 200;
    if (!wifi_up() || vt < register_ok_at) return answer(503, "down");
    return answer(201, R"({"data":{"device_id":"d-1","api_key":"k","claim_code":"ABC234"}})");
  }
};
namespace esphome::json {
template<typename F> bool parse_json(const std::string &b, F f) {
  JsonDocument d;
  if (deserializeJson(d, b)) return false;
  return f(d.as<JsonObject>());
}
}  // namespace esphome::json
struct Ntp {
  struct T { bool v; bool is_valid() const { return v; } long long timestamp; };
  // The night of 2026-12-22 in Chicago, 23:00 as the display boots.
  T now() { return {clock_kept || clock_set || (wifi_up() && vt >= wifi_up_at + ntp_after_wifi), 1798002000LL + (long long) (vt / 1000)}; }
};
static int fake_settimeofday(const struct timeval *, const void *) { clock_set = true; return 0; }
#define settimeofday fake_settimeofday
static int light_pct = -1;
struct Backlight {
  struct C { float b = -1; bool on; void set_brightness(float v) { b = v; } void set_transition_length(int) {} void perform() { light_pct = on ? (int) (b * 100 + 0.5f) : 0; } };
  C turn_on() { C c; c.on = true; return c; }
  C turn_off() { C c; c.on = false; return c; }
};
static Backlight backlight;
#define id(x) x
// The brightness number's own on_value: it lights the backlight.
static void number_on_value(float x) {
#include "gen_level.inc"
}
#undef id
struct Num { struct C { float v; void set_value(float x) { v = x; } void perform() { number_on_value(v); } }; C make_call() { return {}; } };
struct Sensor { float state; bool has_state() { return true; } };
struct Radio { struct { std::string latest_version; } update_info; int state = 0; };
namespace esphome::update { enum { UPDATE_STATE_NO_UPDATE }; }
namespace luxwx_net { static std::string failure_detail(const std::string &) { return "no connection"; } }
namespace luxwx_status { static void resolve(const char *) {} }
namespace luxtokens_net { static uint64_t busy_until = 0; static bool usage_idle() { return vt >= busy_until; } }
struct LogError { void execute(const std::string &c, const std::string &d) { note("error %s: %s", c.c_str(), d.c_str()); } };
#define LV_ANIM_OFF 0
#define lv_bar_set_value(...) do {} while (0)
#define lv_label_set_text(...) do {} while (0)
#define lv_refr_now(...) do {} while (0)

// ---- the globals the scripts use
static Http http_client;
static Ntp ntp;
static Num brightness_number;
static Radio radio_firmware;
static LogError log_error;
static Sensor luxtokens_d1001_battery_voltage;
static Sensor usb_present_s;
struct Usb { bool state; } static usb_present;
static int device_state = 0, active_screen = 0;
static std::string ap_pin, api_base, ap_ssid, saved_ssid, claim_code, display_name, station_name, status_message, wake_reason = "timer", firmware_url;
static bool ota_success_pending = false, ota_report_updated = false, image_by_ota = false, claim_code_changed = false, device_disabled = false, radio_update_due = false, cycle_config_ok = false, cycle_overview_ok = false;
static uint32_t operational_start_ms, computed_refresh_ms, claim_poll_start;
static std::string builtin_server = "https://srv.test";
#define id(x) x

#include "gen_decl.inc"
static void stub_do_fetch_config() {
  configs++;
  luxtokens_net::busy_until = vt + 1500;   // the usage task; the answer is delivered on the 16 ms interval
  App.scheduler.set_timeout((Component *) nullptr, 4242u, 1490, []() {
    if (!wifi_up()) return;
    cycle_config_ok = true;
    luxwx_nvs::write_u8("claimed", vt >= claimed_at ? 1 : 0);
  });
}
static void stub_do_post_telemetry() { telemetries++; luxtokens_net::busy_until = vt + 800; }
static void stub_do_ota() {}
static void stub_render_screen() { note("screen %d", active_screen); }
static void stub_fetch_overview() { overviews++; luxtokens_net::busy_until = vt + 800; }
static void stub_rotation_start() {}
// OVERVIEW painted as the pages come back, before its own read.
static int headers = 0;
static void stub_paint_header() { headers++; }
#include "gen_body.inc"
// rotation_tick's backlight schedule.
static void backlight_tick() {
  using namespace luxtokens_ui;
  Rotation &r = rotation();
  uint32_t now_ms = millis();
#include "gen_tick.inc"
}

void setup() {
  register_all();
  App.looping_components_.init(64);
  App.setup();
}

// The file's intervals, on ESPHome's scheduler as its interval component puts them there.
struct Ticker : Component { };
static Ticker ticker;
static int ticks16 = 0;
static void start_intervals() {
  App.scheduler.set_interval(&ticker, "16ms", 16, []() { ticks16++; });      // usage_deliver
  App.scheduler.set_interval(&ticker, "1s", 1000, []() { backlight_tick(); });
  App.scheduler.set_interval(&ticker, "5s", 5000, []() { interval_5s(); });  // the real one
  App.scheduler.set_interval(&ticker, "30s", 30000, []() {});
  App.scheduler.set_interval(&ticker, "60s", 60000, []() {});
}
static const char *self; static int probes = 0, fired = 0;
static void run_until(uint64_t t) {
  while (vt < t) {
    App.loop();
    if (wifi_up()) last_conn = vt;
    // wifi_component.cpp:993 reboot_timeout, 15 min by default, no station on the fallback AP
    else if (vt - last_conn > 900000) {
      printf("  ESPHome wifi reboot_timeout at %.0f s\n", vt / 1000.0); fflush(stdout);
      execl(self, self, "outage_left", std::to_string(wifi_up_at > vt ? wifi_up_at - vt : 0).c_str(), nullptr);
    }
  }
}

int main(int argc, char **argv) {
  std::string s = argv[1]; self = argv[0]; int press_at = 0;
  arch_init();
  auto claimed_device = []() {
    luxwx_nvs::S["server_url"] = "https://srv.test"; luxwx_nvs::S["server_builtin"] = "https://srv.test";
    luxwx_nvs::S["device_id"] = "d-1"; luxwx_nvs::S["api_key"] = "k"; luxwx_nvs::U["claimed"] = 1;
    luxwx_nvs::U["provisioned"] = 1; luxwx_nvs::S["saved_ssid"] = "home";
    claimed_at = 0;
  };
  uint64_t end = 4 * 3600000ull;
  usb_present.state = true;
  luxtokens_d1001_battery_voltage.state = 4.0f;
  if (s == "outage_60s") { claimed_device(); wifi_up_at = 60000; }          // control
  else if (s == "outage_3min") { claimed_device(); wifi_up_at = 180000; }   // the router boots slower
  else if (s == "claim_clock_kept") { clock_kept = true; claimed_at = 300000; }   // control
  else if (s == "claim_clock_late") { claimed_at = 300000; }               // SNTP 2 s after WiFi
  else if (s == "claim_after_40min") { clock_kept = true; claimed_at = 40 * 60000; }
  else if (s == "claim_server_late") { clock_kept = true; register_ok_at = 100000; claimed_at = 600000; }
  else if (s == "unclaimed_then_claimed") { claimed_device(); clock_kept = true; claimed_at = 600000; }
  else if (s == "low_batt_plugged") { claimed_device(); usb_present.state = false; luxtokens_d1001_battery_voltage.state = 3.3f; }
  else if (s == "low_batt_usb") { claimed_device(); luxtokens_d1001_battery_voltage.state = 3.3f; }  // control
  else if (s == "outage_left") { claimed_device(); wifi_up_at = 1000 + atoll(argv[2]); }
  else if (s == "no_server") { builtin_server = ""; wifi_up_at = 180000; }  // set over USB, no server yet
  else if (s == "outage_20min") { claimed_device(); wifi_up_at = 20 * 60000; }
  else if (s == "outage_15m40") { claimed_device(); wifi_up_at = 940000; }
  else if (s == "outage_unclaimed") { claimed_device(); luxwx_nvs::U["claimed"] = 0; wifi_up_at = 180000; claimed_at = 600000; }
  else if (s == "improv_ntp_late") { improv = true; wifi_up_at = 103000; ntp_after_wifi = 12000; claimed_at = 600000; }
  else if (s == "improv_clock") { improv = true; clock_kept = true; wifi_up_at = 103000; claimed_at = 600000; }
  else if (s == "unclaimed_clock_wait") { claimed_device(); claimed_at = 600000; }
  else if (s == "press_after") { claimed_at = 300000; press_at = 400; }
  else if (s == "press_100ms") { claimed_at = 300000; press_at = -1; }
  else if (s == "low_batt_flap" || s == "low_batt_stays") { claimed_device(); usb_present.state = false; luxtokens_d1001_battery_voltage.state = 3.3f; }
  else if (s == "probes_sched") { clock_kept = true; claimed_at = 40 * 60000; }
  else if (s == "probes_boot") { clock_kept = true; claimed_at = 40 * 60000 - 11 * 60000; }
  // The claim lands between the cycle's /config answer and the first claim poll.
  else if (s == "unclaimed_claimed_at_once") { claimed_device(); clock_kept = true; claimed_at = 2600; }
  else if (s.rfind("light_", 0) == 0) {  // WiFi 3 minutes late, the clock kept over the restart: the schedule's level
    claimed_device(); clock_kept = true; wifi_up_at = 180000; end = 2 * 3600000ull;
    using namespace luxwx_nvs;
    U["bright_set"] = 1; U["bright_day"] = 90; U["bright_night"] = 5; U["tz_offset"] = 720 - 360;
    U["night_start"] = s == "light_day" ? 8 : 22; U["night_end"] = s == "light_day" ? 9 : 7;
    U["night_mode"] = luxtokens_ui::night_mode_byte(s == "light_off" ? luxtokens_ui::NightMode::Off : luxtokens_ui::NightMode::Dim);
  }
  else return 2;
  setup();
  start_intervals();
  if (s.rfind("probes", 0) == 0) {
    uint64_t from = claimed_at - 20000;
    for (int i = 0; i < 8000; i++) { probes++; App.scheduler.set_timeout(&ticker, (uint32_t) (100000 + i), (uint32_t) (from - vt + i * 7), []() { fired++; }); }
  }
  state_machine->execute();
  if (press_at > 0) { run_until(press_at * 1000ull); note("BOOT short press"); if (device_state == 3) state_operational->execute(); }
  if (press_at < 0) { while (!claimed_seen) App.loop(); run_until(claimed_seen + 50); note("BOOT short press"); if (device_state == 3) state_operational->execute(); }
  if (s == "low_batt_flap") for (int i = 0; i < 20; i++) { run_until(600000 + i * 2000); usb_present.state = i % 2 == 0; if (i == 0) note("USB flapping, ends unplugged"); }
  if (s == "low_batt_plugged") { run_until(600000); note("USB plugged in"); usb_present.state = true; end = 5 * 3600000ull; }
  run_until(end);
  int first = 0; double gap = 1e9; uint64_t ref = claimed_seen ? claimed_seen : 0;
  for (size_t i = 0; i < cycles.size(); i++) { if (cycles[i] >= ref && cycles[i] < ref + 299000) first++; if (i) gap = std::min(gap, (cycles[i] - cycles[i - 1]) / 1000.0); }
  printf("     cycle starts=%zu, in the 299 s after claim/boot=%d, least gap=%.0f s, telemetry=%d, screen=%d%s\n", cycles.size(), first, gap, telemetries, active_screen,
         probes ? (" one-shot timers lost=" + std::to_string(probes - fired) + " ticks16=" + std::to_string(ticks16)).c_str() : "");
  // On the usage pages with the cycle running; a claim starts it once, and drops no timer due then.
  bool alive = active_screen >= 12 && overviews > 5 && headers > 0 && probes == fired;
  if (s.rfind("claim", 0) == 0 || s.rfind("unclaimed", 0) == 0 || s.rfind("improv", 0) == 0) alive = alive && first == 1;
  if (s == "low_batt_flap" || s == "low_batt_stays") alive = active_screen == 11;  // unplugged and flat: the notice stays
  if (s.rfind("light_", 0) == 0) {
    int want = s == "light_day" ? 90 : s == "light_off" ? 0 : 5;
    printf("     backlight %d%%, the schedule says %d%%\n", light_pct, want);
    alive = alive && light_pct == want;
  }
  if (s == "no_server") alive = active_screen == 1 && device_state == 1;           // SETUP asks for the server
  printf("%s %s: after %.0f h screen=%d state=%d claimed=%d config cycles=%d overview reads=%d polls=%d\n",
         alive ? "ok  " : "FAIL", s.c_str(), end / 3600000.0, active_screen, device_state, luxwx_nvs::read_u8("claimed"),
         configs, overviews, polls);
  fflush(stdout);
  _exit(alive ? 0 : 1);
}
