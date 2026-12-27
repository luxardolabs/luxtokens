// The update scripts of common/base-d1001.yaml (the boot check, the gate, the download, the 10-minute
// limit and the confirmation), cut from the file by run.sh and run over a model of ESP-IDF's update slots,
// HTTP client, flash and task watchdog with a virtual clock: a stalled network, a crash mid-download, a
// build that rolls back, an outage.
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <map>
#include <string>
#include <functional>
#include <vector>
#include <sys/time.h>
#include "common/d1001/ota_confirm.h"
#include "common/d1001/status_line.h"
#include "common/d1001/usage_format.h"
#include "components/luxwx_captive_portal/portal_input.h"
// ---- virtual time and the loop task's watchdog (esp32/__init__.py: 5 s, panic; hal.cpp: loop task subscribed)
static uint64_t WDT_MS = 5000; static bool power_cut_mid=false; static int safe_modes=0, rtc=0;
static uint64_t now_ms = 0, boot_ms = 0, fed_ms = 0, epoch0 = 1766400000;
struct Panic {}; struct Restart {};
static void block_for(uint64_t ms) { now_ms += ms; if (now_ms - fed_ms > WDT_MS) throw Panic{}; }
static int vgettimeofday(struct timeval *tv, void *) { tv->tv_sec = epoch0 + now_ms / 1000; tv->tv_usec = 0; return 0; }
#define gettimeofday vgettimeofday
static uint32_t millis() { return (uint32_t)(now_ms - boot_ms); }
static uint64_t app_last=0; struct { void feed_wdt() { if (now_ms-app_last>1000) { fed_ms = app_last = now_ms; } } } App; /* application.h WDT_FEED_INTERVAL_MS */
struct PowerCut {};
namespace esphome { namespace watchdog { struct WatchdogManager { WatchdogManager(uint32_t t) { WDT_MS=t; fed_ms=now_ms; } ~WatchdogManager() { WDT_MS=5000; fed_ms=now_ms; } }; } }
static void (*at_shutdown)() = nullptr; static int esp_register_shutdown_handler(void (*f)()) { at_shutdown = f; return 0; }
[[noreturn]] static void esp_restart() { if (at_shutdown) at_shutdown(); throw Restart{}; } // a crash runs no handler
#define ESP_LOGE(t, f, ...) do { if (verbose) std::printf("    E " f "\n", ##__VA_ARGS__); } while (0)
#define ESP_LOGW ESP_LOGE
#define ESP_LOGI ESP_LOGE
static bool verbose = false;
#pragma GCC diagnostic ignored "-Wformat"
// ---- NVS
namespace luxwx_nvs {
static std::map<std::string, std::string> s; static std::map<std::string, uint32_t> n;
std::string read_string(const char *k) { return s[k]; } static int cut_after = -1;  // the power goes after this many more writes
void wrote() { if (cut_after > 0 && --cut_after == 0) { cut_after = -1; throw 0; } }
bool write_string(const char *k, const std::string &v) { s[k] = v; wrote(); return true; }
uint8_t read_u8(const char *k) { return n[k]; } bool write_u8(const char *k, uint8_t v) { n[k] = v; wrote(); return true; }
uint32_t read_u32(const char *k) { return n[k]; } bool write_u32(const char *k, uint32_t v) { n[k] = v; return true; }
}
// ---- ESP-IDF OTA: two otadata entries, as documented for app rollback
typedef int esp_err_t; enum { ESP_OK = 0, ESP_FAIL = -1, ESP_ERR_OTA_VALIDATE_FAILED = 0x1503, ESP_ERR_HTTP_CONNECT = 0x7002, ESP_ERR_HTTP_EAGAIN = 0x7007 };
static const char *esp_err_to_name(int e) { return e == 0x7007 ? "ESP_ERR_HTTP_EAGAIN" : e == 0x8001 ? "ESP_ERR_ESP_TLS_BASE" : e == 0x7002 ? "ESP_ERR_HTTP_CONNECT" : e == 0x1503 ? "ESP_ERR_OTA_VALIDATE_FAILED" : "ESP_FAIL"; }
typedef enum { ESP_OTA_IMG_NEW, ESP_OTA_IMG_PENDING_VERIFY, ESP_OTA_IMG_VALID, ESP_OTA_IMG_INVALID, ESP_OTA_IMG_ABORTED } esp_ota_img_states_t;
struct esp_partition_t { const char *label; std::string image; bool whole; int subtype; int erase_size = 4096; };
static esp_partition_t slot[2] = {{"ota_0", "V1", true, 0x10}, {"ota_1", "V0", true, 0x11}};
struct Entry { uint32_t seq; esp_ota_img_states_t st; }; static Entry od[2] = {{1, ESP_OTA_IMG_VALID}, {0, ESP_OTA_IMG_VALID}};
static int running = 0;
static bool bad(const Entry &e) { return e.seq == 0 || e.st == ESP_OTA_IMG_INVALID || e.st == ESP_OTA_IMG_ABORTED; }
static int active() { if (bad(od[0]) && bad(od[1])) return -1; if (bad(od[0])) return 1; if (bad(od[1])) return 0; return od[0].seq > od[1].seq ? 0 : 1; }
static void bootloader() { for (auto &e : od) if (e.seq && e.st == ESP_OTA_IMG_PENDING_VERIFY) e.st = ESP_OTA_IMG_ABORTED;
  int a = active(); running = (od[a].seq - 1) % 2; if (od[a].st == ESP_OTA_IMG_NEW) od[a].st = ESP_OTA_IMG_PENDING_VERIFY; }
enum { ESP_PARTITION_TYPE_DATA = 1, ESP_PARTITION_SUBTYPE_DATA_OTA = 0, ESP_PARTITION_SUBTYPE_APP_OTA_MIN = 0x10 };
struct esp_ota_select_entry_t { uint32_t ota_seq, crc; }; static uint32_t bootloader_common_ota_select_crc(const esp_ota_select_entry_t *e) { return ~e->ota_seq; }
static const esp_partition_t *esp_partition_find_first(int, int, const char *) { static const esp_partition_t record = {"otadata"}; return &record; }
static int esp_partition_read(const esp_partition_t *, size_t at, void *out, size_t) { uint32_t q = od[at / 4096].seq; *(esp_ota_select_entry_t *) out = {q, ~q}; return ESP_OK; }
static const esp_partition_t *esp_ota_get_running_partition() { return &slot[running]; }
static int esp_ota_get_state_partition(const esp_partition_t *p, esp_ota_img_states_t *st) { for (auto &e : od) if (e.seq && &slot[(e.seq - 1) % 2] == p && !bad(e)) { *st = e.st; return ESP_OK; } return ESP_FAIL; }
static const esp_partition_t *esp_ota_get_last_invalid_partition() { const Entry *b = nullptr; for (auto &e : od) if (e.seq && bad(e) && (!b || e.seq > b->seq)) b = &e; return b ? &slot[(b->seq - 1) % 2] : nullptr; }
static int esp_ota_mark_app_valid_cancel_rollback() { od[active()].st = ESP_OTA_IMG_VALID; return 0; }
static const esp_partition_t *esp_ota_get_next_update_partition(void *) { return &slot[1 - running]; }
typedef int esp_ota_handle_t; enum { OTA_WITH_SEQUENTIAL_WRITES }; static std::string written; static int installs = 0;
static int esp_ota_begin(const esp_partition_t *, int, int *h) { *h = 1; written.clear(); od[1-active()] = {0, ESP_OTA_IMG_VALID}; return 0; } /* esp_ota_ops.c: esp_ota_invalidate_inactive_ota_data_slot */
static int esp_ota_write(int, const char *b, int n) { written.append(b, n); return 0; }
static int esp_ota_abort(int) { return 0; }
static std::string srv_image; 
static bool image_ok = true;  // what esp_ota_end's own image check would say
static int esp_ota_end(int) { return image_ok ? ESP_OK : ESP_ERR_OTA_VALIDATE_FAILED; }
static std::string srv_ver;
static int esp_ota_set_boot_partition(const esp_partition_t *p) { int i = p - slot; slot[i].image = srv_ver; int a = active(); uint32_t q = od[a].seq; do q++; while ((int)((q - 1) % 2) != i); od[1 - a] = {q, ESP_OTA_IMG_NEW}; installs++; return 0; }
struct md5_context_t { uint32_t h; }; static void esp_rom_md5_init(md5_context_t *c) { c->h = 7; }
static void esp_rom_md5_update(md5_context_t *c, const char *b, int n) { while (n--) c->h = c->h * 31 + (uint8_t)*b++; }
static void esp_rom_md5_final(unsigned char *o, md5_context_t *c) { std::memset(o, 0, 16); std::memcpy(o, &c->h, 4); }
static std::string md5_of(const std::string &d) { md5_context_t c; esp_rom_md5_init(&c); esp_rom_md5_update(&c, d.data(), d.size()); unsigned char r[16]; esp_rom_md5_final(r, &c); char h[33]; for (int i = 0; i < 16; i++) sprintf(h + i * 2, "%02x", r[i]); return h; }
// ---- the server, over esp_http_client's stream calls: each blocks up to timeout_ms, feeding nothing
struct esp_http_client_config_t { const char *url; int timeout_ms; bool keep_alive_enable; int (*crt_bundle_attach)(void *); };
static int esp_crt_bundle_attach(void *) { return 0; }
typedef int *esp_http_client_handle_t; static int hc; static int to; static size_t pos; static int http_opens = 0; static std::string opened_url, sent_auth;
static bool srv_up = true; static uint64_t stall_connect = 200, stall_mid = 0; static size_t srv_cut = std::string::npos;
static esp_http_client_handle_t esp_http_client_init(esp_http_client_config_t *c) { to = c->timeout_ms; pos = 0; opened_url = c->url; return &hc; }
static void esp_http_client_set_header(int *, const char *, const char *v) { sent_auth = v; }
static int esp_http_client_open(int *, int) { http_opens++; if (!srv_up) { block_for(20); return ESP_ERR_HTTP_CONNECT; } block_for(stall_connect < (uint64_t)to ? stall_connect : to); return stall_connect < (uint64_t)to ? ESP_OK : ESP_ERR_HTTP_CONNECT; }
static int srv_status = 200;  // -1: the connection went before the headers were in, as esp_http_client.c gives it
static int srv_headers = -1;  // what it returns with no headers: -0x7007 when the wait ran out
static int esp_http_client_fetch_headers(int *) { return srv_status < 0 ? srv_headers : (int)srv_image.size(); } static int esp_http_client_get_status_code(int *) { return srv_status; }
static bool srv_drop = false;  // a cut answer is a lost connection (read fails), not an end
static int esp_http_client_read(int *, char *b, int n) { size_t end = srv_cut < srv_image.size() ? srv_cut : srv_image.size(); if (pos >= srv_image.size() / 2 && pos < srv_image.size() / 2 + 1024 && stall_mid) { if (power_cut_mid) throw PowerCut{}; block_for(std::min<uint64_t>(stall_mid,to)); if (stall_mid>=(uint64_t)to) return -0x7007; } if (pos >= end) return srv_drop && end < srv_image.size() ? -1 : 0; size_t k = std::min((size_t)n, end - pos); std::memcpy(b, srv_image.data() + pos, k); pos += k; return k; }
static int tls_error = 0; static int esp_http_client_get_and_clear_last_tls_error(int *, int *code, int *) { *code = tls_error; return tls_error ? 0x8001 : 0; }
enum { MALLOC_CAP_INTERNAL = 1, MALLOC_CAP_8BIT = 2 }; static size_t heap_caps_get_free_size(int) { return 9120; } static size_t heap_caps_get_largest_free_block(int) { return 4096; }
static void esp_http_client_close(int *) {} static void esp_http_client_cleanup(int *) {}
// ---- the display's globals and widgets
#define id(x) x
static std::string firmware_url, firmware_md5, firmware_offer_version, api_base = "https://srv.example", wake_reason;
static std::string usage_read_at; static bool usage_stale, overview_up = true;
static bool ota_success_pending, ota_report_updated, image_by_ota, cycle_config_ok; static int active_screen = 12; static int firmware_bar, firmware_progress_lbl;
struct Bin { bool state; } usb_present{true}; struct Sen { bool has_state() { return true; } float state = 4.0; } luxtokens_d1001_battery_voltage;
static int errors_sent = 0; static std::string ota_refusal_told; static uint32_t ota_pause_told;
static std::string last_error, last_failure; static int pauses_said = 0; struct { void execute(const std::string &c, const std::string &d) { if (c == "firmware_download_failed") last_failure = d; if (c == "ota_paused") pauses_said++; last_error = c + ": " + d; errors_sent++; luxwx_status::record(c, d, ""); } } log_error;
#define LV_ANIM_OFF 0
static void lv_bar_set_value(int, int, int) {} static void lv_label_set_text(int, const char *) {} static void lv_refr_now(void *) {}
// ---- the lambdas themselves, copied by extract.py
static void on_boot_800() {
#include "boot.inc"
}
static void ota_gate() {
#include "gate.inc"
}
static void ota_download() {
#include "dl.inc"
}
static void overdue_tick() {
#include "overdue.inc"
}
static void confirm() {
#include "confirm.inc"
}
static bool offered() {
#include "offered.inc"
}
// ---- one boot and one config cycle, in state_operational's order (base-d1001.yaml:1467-1575)
static std::map<std::string, bool> crashes_early;
static int panics = 0;
static void boot() {
  for (;;) { boot_ms = fed_ms = now_ms; bootloader(); firmware_url = firmware_md5 = firmware_offer_version = wake_reason = ""; at_shutdown = nullptr; usage_read_at = ""; usage_stale = false; ota_success_pending = ota_report_updated = image_by_ota = false; ota_refusal_told = ""; ota_pause_told = 0; luxwx_status::state() = {}; WDT_MS=5000; app_last=now_ms;
 if (crashes_early[slot[running].image]) { now_ms += 1000; continue; }
 if (rtc>=10) { rtc=0; safe_modes++; now_ms+=300000; continue; } rtc++; /* safe_mode.cpp */
    try { on_boot_800(); } catch (int) { continue; } return; }
}
static std::string srv_link = "https://srv.example";  // the address the server puts in its link
static bool cycle() {  // false: the display restarted
  bool answered = srv_up; if (now_ms-boot_ms>900000) rtc=0;
  now_ms += 1000; fed_ms = now_ms;
  if (answered) {  // the fields do_fetch_config takes from the answer; a failed config writes none of them
    bool offer = !srv_ver.empty() && srv_ver != slot[running].image;
    std::map<std::string, std::string> f = {{"firmware_url", srv_link + "/api/v1/devices/x/firmware/" + srv_ver}, {"firmware_md5", md5_of(srv_image)}, {"firmware_version", srv_ver}};
    auto safe_str = [&](const char *k) { return offer ? f[k] : std::string(); };
#include "offer.inc"
  }
  try {
    cycle_config_ok = answered;
    if (offered()) { ota_gate(); if (!firmware_url.empty()) { fed_ms = app_last = now_ms; ota_download(); } }
    if (srv_up && overview_up) usage_read_at = "now", usage_stale = false; else usage_stale = true;
    if (luxtokens_ui::ota_confirm_now(ota_success_pending, answered, srv_up && overview_up)) confirm();
  } catch (Panic &) { panics++; boot(); return false; } catch (PowerCut &) { boot(); return false; } catch (Restart &) { boot(); return false; }
  return true;
}
static void idle(uint64_t ms) { for (uint64_t t = 0; t < ms; t += 30000) { now_ms += 30000; fed_ms = now_ms; try { overdue_tick(); } catch (Restart &) { boot(); return; } } }
static void reset(const char *offer) { luxwx_nvs::s.clear(); luxwx_nvs::n.clear(); slot[0] = {"ota_0", "V1", true, 0x10}; slot[1] = {"ota_1", "V0", true, 0x11}; od[0] = {1, ESP_OTA_IMG_VALID}; od[1] = {0, ESP_OTA_IMG_VALID};
  crashes_early.clear(); overview_up = true; srv_ver = offer; srv_image = std::string(200000, 'x'); srv_up = true; stall_connect = 200; stall_mid = 0; srv_cut = std::string::npos; srv_status = 200; srv_headers = -1; srv_drop = false; tls_error = 0; image_ok = true; panics = installs = http_opens = 0; safe_modes = rtc = 0; power_cut_mid=false; api_base = "https://srv.example"; last_error = ""; boot(); }
static int red = 0;
static void check(bool ok, const char *name, const std::string &saw) { if (!ok) { std::printf("FAIL %s | %s\n", name, saw.c_str()); red++; } }
#define S std::to_string

static void many(int n){ for (int i=0;i<n;i++) if (cycle()) idle(300000); }
int main() {
  auto R=[]{ return "running "+slot[running].image+", panics "+S(panics)+", opens "+S(http_opens)+", fails "+S(luxwx_nvs::read_u8("ota_fails"))+", safe modes "+S(safe_modes); };
  reset("V2"); stall_mid=3000; cycle(); check(slot[running].image=="V2"&&!panics,"1 control: 3 s stall updates",R());
  reset("V2"); srv_cut=100000; many(5); check(!panics&&http_opens==3,"1 control: cut downloads pause after 3",R());
  reset("V2"); stall_mid=6000; cycle(); check(slot[running].image=="V2"&&!panics,"1a a 6 s stall is ridden out",R());
  reset("V2"); stall_mid=60000; { uint64_t t=now_ms; many(11); check(!panics&&http_opens==3,"1b a stall past the socket timeout each try: 3 tries then pause",R()+", in "+S((now_ms-t)/1000)+" s"); }
  reset("V2"); stall_connect=60000; many(11); check(!panics&&http_opens==3,"1c TLS never answered: 3 tries then pause",R());
  reset("V2"); stall_mid=1; power_cut_mid=true; many(11); check(http_opens==3,"1d the display dies mid-download each try (crash, brownout): 3 tries then pause",R());
  reset("V2"); stall_mid=1; power_cut_mid=true; cycle(); power_cut_mid=false; cycle(); many(1); check(slot[running].image=="V2"&&!ota_success_pending&&luxwx_nvs::read_u8("ota_fails")==0,"1e control: one power cut, then a success leaves no count",R());
  // the pause a year-old pause_ts left behind
  reset("V2"); srv_cut=100000; many(3); now_ms+=86500000ull; srv_cut=std::string::npos; stall_mid=1; power_cut_mid=true; int o=http_opens; many(40); check(http_opens-o==1,"1f after an earlier pause ran out, dying each try pauses again",S(http_opens-o)+" more opens, "+R());
  // The pause after three failures is an hour, then six, then a day; the footer says until when, once
  // each; another build offered, or one that gets through, ends it.
  auto footer = [] { return luxwx_status::state().text; };
  reset("V2"); luxwx_nvs::write_u32("tz_offset", 720-360); srv_cut=100000; { std::vector<int> at; uint64_t t=now_ms; pauses_said=0; for (int i=0;i<12*56;i++) { int before=http_opens; if (cycle()) idle(300000); if (http_opens>before) at.push_back((int)((now_ms-t)/60000)); }
    std::string gaps; for (size_t i=1;i<at.size();i++) gaps+=S((at[i]-at[i-1]+4)/60)+" "; check(gaps=="0 0 1 6 24 24 ","1g waits an hour, six, then a day","hours between tries: "+gaps); check(pauses_said==5,"1g each pause said once",S(pauses_said)+" said"); }
  reset("V2"); luxwx_nvs::write_u32("tz_offset", 720-360); srv_cut=100000; many(4); check(footer().find("Retrying: update at ")==0&&(footer().find(" AM")!=std::string::npos||footer().find(" PM")!=std::string::npos),"1g the footer says when","'"+footer()+"'");
  srv_ver=""; many(1); check(footer().empty(),"1g no build offered: the footer is clear","'"+footer()+"'");
  reset("V2"); srv_cut=100000; many(4); srv_ver="V3"; srv_cut=std::string::npos; many(1); check(slot[running].image=="V3"&&footer().empty(),"1g another build is taken at once",R()+", footer '"+footer()+"'");
  reset("V2"); srv_cut=100000; many(4); srv_ver="V3"; int v3=http_opens; many(6); check(http_opens-v3==3,"1g another build has three tries of its own",S(http_opens-v3)+" tries");
  reset("V2"); srv_cut=100000; many(4); srv_cut=std::string::npos; many(13); check(slot[running].image=="V2","1g taken an hour later once downloads work",R());
  // A failure names its step, how far it got, TLS's code and the internal RAM left
  reset("V2"); stall_mid=60000; tls_error=-0x7f00; cycle(); check(last_failure=="read at 100352 of 200000 bytes: ESP_ERR_HTTP_EAGAIN (ESP_ERR_ESP_TLS_BASE), TLS -0x7f00; internal RAM 9120 free, 4096 in one piece","1h a failed read is named","'"+last_failure+"'"); check(footer()=="Retrying: update (failed)"&&luxwx_status::state().history[0].find("read at 100352")!=std::string::npos,"1h the footer is short","'"+footer()+"'");
  reset("V2"); stall_connect=60000; cycle(); check(last_failure.find("connect at 0 of 0 bytes: ESP_ERR_HTTP_CONNECT")==0,"1h a failed connect is named","'"+last_failure+"'");
  reset("V2"); srv_cut=100000; srv_drop=true; cycle(); check(last_failure.find("read at 100000 of 200000 bytes: ESP_FAIL, TLS 0x0;")==0,"1h a lost connection is no timeout","'"+last_failure+"'");
  reset("V2"); srv_status=-1; cycle(); check(last_failure.find("answer at 0 of 0 bytes: ESP_FAIL,")==0&&last_failure.find("internal RAM 9120")!=std::string::npos,"1h dropped before the headers: named in full","'"+last_failure+"'");
  reset("V2"); srv_status=-1; srv_headers=-0x7007; cycle(); check(last_failure.find("answer at 0 of 0 bytes: ESP_ERR_HTTP_EAGAIN,")==0,"1h no answer in time: a timeout","'"+last_failure+"'");
  reset("V2"); srv_status=404; cycle(); check(last_failure=="the server answered HTTP 404"&&footer()=="Retrying: update (failed)","1h a refusal is named, and tried again","'"+last_failure+"', footer '"+footer()+"'");
  // The pause stays in the footer: past another step's error that came and went, and an offer withdrawn and back
  reset("V2"); srv_cut=100000; many(4); luxwx_status::record("usage_fetch_failed","HTTP 502",""); luxwx_status::resolve("usage_fetch_failed"); { size_t kept=luxwx_status::state().history.size(); int sent=pauses_said; many(2); check(footer().find("Retrying: update at ")==0&&luxwx_status::state().history.size()==kept&&pauses_said==sent,"1i the pause is shown again, not said again","'"+footer()+"'"); }
  reset("V2"); srv_cut=100000; many(4); luxwx_status::record("usage_fetch_failed","HTTP 502",""); many(1); check(footer()=="Retrying: usage (HTTP 502)","1i a newer error is not hidden by it","'"+footer()+"'");
  reset("V2"); srv_cut=100000; many(4); srv_ver=""; many(1); srv_ver="V2"; many(1); check(footer().find("Retrying: update at ")==0,"1i the offer withdrawn and back: the footer says when","'"+footer()+"'");
  // 2
  auto twice=[](bool early){ reset("V2"); crashes_early["V2"]=true; cycle(); srv_ver="V3"; crashes_early["V3"]=early; int n=installs; for(int i=0;i<10;i++){ bool st=cycle(); if(!early&&slot[running].image=="V3"){srv_up=false;idle(660000);srv_up=true;} else if(st) idle(300000);} return installs-n; };
  int a=twice(false); check(a==2,"2 control: V3 never reaches the server: installed twice, then refused","installs "+S(a)+", refused "+luxwx_nvs::read_string("ota_refused"));
  a=twice(true); check(a==1,"2 V3 crashes before on_boot 800: installed once","installs "+S(a)+", refused "+luxwx_nvs::read_string("ota_refused")+", wake '"+wake_reason+"'");
  reset("V2"); crashes_early["V2"]=true; cycle(); srv_ver="V3"; stall_connect=200; { /* config answers, the firmware connection does not, then a reboot */ firmware_url="https://srv.example/f"; firmware_offer_version="V3"; srv_up=false; ota_gate(); fed_ms=app_last=now_ms; ota_download(); srv_up=true; boot(); many(2); check(slot[running].image=="V3","2 control: V3's download never connected, then a power cycle: V3 still taken",R()+", refused "+luxwx_nvs::read_string("ota_refused")); }
  // 3: an outage past the 10-minute limit rolls the update back, and it is taken again once the server is back
  for (int out : {200,330,600}) { reset("V2"); cycle(); srv_up=false; uint64_t t=now_ms; for(int i=0;i<4&&slot[running].image=="V2"&&!(srv_up&&!ota_success_pending);i++){ if((now_ms-t)/1000>=(uint64_t)out) srv_up=true; if(!cycle()) break; for(int k=0;k<10&&slot[running].image=="V2";k++){ idle(30000); if((now_ms-t)/1000>=(uint64_t)out) srv_up=true; } } srv_up=true; last_error=""; many(3);
    bool kept=slot[running].image=="V2"; check(kept&&!ota_success_pending&&luxwx_nvs::read_string("ota_refused").empty(),("3 outage of "+S(out)+" s from the update's restart").c_str(),R()+", refused "+luxwx_nvs::read_string("ota_refused")+", error '"+last_error+"'"); }
  // Its second try is its last, whether it runs out of time or crashes; confirmed, the next outage counts anew
  auto outage=[]{ srv_up=false; idle(660000); srv_up=true; };
  reset("V2"); cycle(); outage(); int one=installs; cycle(); cycle(); int two=installs; outage(); last_error=""; many(5);
  check(one==1&&two==2&&installs==2&&slot[running].image=="V1"&&last_error.find("ota_rolled_back: V2")==0,"3 out of time twice: refused and said",S(installs)+" installs, "+R()+", error '"+last_error+"'");
  reset("V2"); cycle(); outage(); crashes_early["V2"]=true; many(5); check(installs==2&&slot[running].image=="V1"&&luxwx_nvs::read_string("ota_refused")=="V2","3 out of time, then a crash: refused",S(installs)+" installs, "+R());
  reset("V2"); cycle(); outage(); many(3); srv_ver="V3"; cycle(); outage(); many(3); check(slot[running].image=="V3"&&installs==4,"3 each build has its own second try",S(installs)+" installs, "+R());
  reset("V2"); cycle(); outage(); many(3); srv_ver="V1"; many(2); srv_ver="V2"; cycle(); outage(); many(3); check(slot[running].image=="V2"&&installs==5,"3 a build confirmed on its second try has one again",S(installs)+" installs, "+R());
  // A person restarting the display in the outage gives up on it as the limit does; a second try waits for a
  // server that answers all the confirmation needs; a power cut in the boot's own writes refuses all the same
  auto by_hand=[]{ try { esp_restart(); } catch (Restart &) { boot(); } };
  reset("V2"); cycle(); srv_up=false; idle(180000); by_hand(); srv_up=true; many(3); check(slot[running].image=="V2"&&installs==2,"3 restarted by hand 3 min into an outage: taken again",S(installs)+" installs, "+R());
  reset("V2"); cycle(); overview_up=false; many(8); int half=installs; overview_up=true; many(3); check(half==1&&installs==2&&slot[running].image=="V2","3 half a server for 40 min does not use up the second try",S(half)+" then "+S(installs)+" installs, "+R());
  for (int w : {1,2}) { reset("V2"); cycle(); outage(); cycle(); cycle(); srv_up=false; for (int k=0;k<19;k++) idle(30000); luxwx_nvs::cut_after=w; idle(60000); luxwx_nvs::cut_after=-1; srv_up=true; many(5); check(installs==2&&slot[running].image=="V1","3 the power goes in the boot's writes after a second timeout: still refused",S(installs)+" installs, cut after "+S(w)+", "+R()); }
  reset("V2"); cycle(); many(1); by_hand(); many(2); check(slot[running].image=="V2"&&installs==1&&luxwx_nvs::read_string("ota_retried").empty(),"3 control: a confirmed build restarted by hand owes nothing",S(installs)+" installs, "+R());
  // A refused build is said once, as something retrying cannot fix, and goes when it is not offered
  auto pill = [] { return luxwx_status::state().text; };
  reset("V2"); crashes_early["V2"]=true; cycle(); many(1); int said=errors_sent; many(12);
  check(errors_sent==said&&pill()=="Needs action: update failed","3 a refused build is reported once",S(errors_sent-said)+" more in an hour, footer '"+pill()+"'");
  luxwx_status::record("usage_fetch_failed","HTTP 502",""); luxwx_status::resolve("usage_fetch_failed"); many(1); check(pill()=="Needs action: update failed","3 a refused build is shown again after another error cleared","footer '"+pill()+"'");
  srv_ver=""; many(1); check(pill().empty(),"3 the offer withdrawn: the footer is clear","footer '"+pill()+"'");
  srv_ver="V2"; many(1); srv_ver="V3"; many(2); check(slot[running].image=="V3"&&pill().empty(),"3 another build offered: taken, the footer clear",R()+", footer '"+pill()+"'");
  reset("V2"); usb_present.state=false; luxtokens_d1001_battery_voltage.state=3.4f; many(1); std::string low=pill(); usb_present.state=true; luxtokens_d1001_battery_voltage.state=4.0f; srv_ver=""; many(1);
  check(!low.empty()&&pill().empty(),"3 the low battery notice goes with its offer","'"+low+"' then '"+pill()+"'");
  reset("V2"); api_base="http://srv.example"; many(1); std::string away=pill(); srv_ver=""; many(1);
  check(away=="Needs action: update address"&&http_opens==0&&pill().empty(),"3 a link on another address: said, not fetched, gone with its offer","'"+away+"' then '"+pill()+"'");
  // 4
  reset("V2"); srv_cut=100000; cycle(); srv_cut=std::string::npos; int b=http_opens; srv_up=false; idle(300000); many(2); check(http_opens==b,"4 no config: no download",S(http_opens-b)+" tried, "+R()); srv_up=true; many(2); check(slot[running].image=="V2","4 server back: update taken",R());
  reset("V2"); srv_cut=100000; cycle(); srv_cut=std::string::npos; many(1); check(slot[running].image=="V2","4 control: one failure, server up",R());
  reset("V2"); srv_up=false; many(3); srv_up=true; many(1); check(slot[running].image=="V2","4 control: outage with no earlier failed download costs nothing",R());
  // 5
  for (const char*u:{"https://srv.example","https://srv.example:443"}) { reset("V2"); std::string t=u; luxtokens_portal::valid_server_url(t); api_base=t; cycle(); check(slot[running].image=="V2",(std::string("5 server typed as ")+u).c_str(),R()+", error '"+last_error+"'"); }
  // The server built into the running image is on record whatever the update wrote: a display never moves over it.
  for (int w=0;w<5;w++) { reset("V2"); luxwx_nvs::s["server_url"]="https://srv.example"; luxwx_nvs::s["server_builtin"]="the update's"; od[1]={2,ESP_OTA_IMG_ABORTED}; if (w) luxwx_nvs::cut_after=w; boot(); luxwx_nvs::cut_after=-1; check(luxwx_nvs::read_u8("ota_rollback")==1&&luxwx_nvs::read_string("server_builtin")=="${api_base}","6 rolled back, the power cut after a write: the old image's own server is on record","cut after "+S(w)+", '"+luxwx_nvs::read_string("server_builtin")+"'"); }
  reset("V2"); luxwx_nvs::s["server_url"]="https://srv.example"; luxwx_nvs::s["server_builtin"]="the last USB install's"; od[0]={3,ESP_OTA_IMG_VALID}; od[1]={4,ESP_OTA_IMG_ABORTED}; boot(); check(luxwx_nvs::read_u8("ota_rollback")==1&&luxwx_nvs::read_string("server_builtin")=="the last USB install's","6 rolled back to an image that came over the air: the record of the last USB install kept","'"+luxwx_nvs::read_string("server_builtin")+"'");
  reset("V2"); luxwx_nvs::s["server_url"]="https://srv.example"; luxwx_nvs::s["server_builtin"]="the old image's"; cycle(); many(1); check(slot[running].image=="V2"&&!ota_success_pending&&image_by_ota&&luxwx_nvs::read_string("server_builtin")=="the old image's","6 an update confirmed: known as one that came over the air, the record of the last USB install kept","'"+luxwx_nvs::read_string("server_builtin")+"'");
  srv_link="https://Srv.Example"; reset("V2"); cycle(); check(slot[running].image=="V2","5 the server's link names its host with capitals",R()+", error '"+last_error+"'"); srv_link="https://srv.example";
  reset("V2"); srv_link=api_base="http://Dev.lan:8000"; cycle(); check(slot[running].image=="V2","5 a plain http server built in with capitals: its update is taken",R()+", error '"+last_error+"'"); srv_link="https://srv.example";
  if (red) { std::printf("ota_update: %d failed\n", red); return 1; }
  std::printf("ota_update: all passed\n"); return 0;
}
