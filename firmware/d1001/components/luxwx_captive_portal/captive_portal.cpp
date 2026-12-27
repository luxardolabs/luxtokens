#include "captive_portal.h"
#ifdef USE_CAPTIVE_PORTAL
#include "esphome/core/log.h"
#include "esphome/core/application.h"
#include "esphome/components/wifi/wifi_component.h"
#include "captive_index.h"
#include "portal_input.h"

#include <atomic>
#include <memory>

#ifdef USE_ESP32
#include "esp_wifi.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "nvs.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#endif

namespace esphome {
namespace captive_portal {

static const char *const TAG = "captive_portal";

// The luxtokens server the display talks to: kept in flash ("luxwx" namespace, "server_url"; the
// firmware writes its built-in one there on first boot), shown in the portal and changed with the
// WiFi; portal_input.h says what a new one may be.
using luxtokens_portal::SERVER_URL_MAX;

static std::string read_server_url() {
  std::string out;
  nvs_handle_t nvs;
  if (nvs_open("luxwx", NVS_READONLY, &nvs) != ESP_OK) return out;
  size_t len = 0;
  if (nvs_get_str(nvs, "server_url", nullptr, &len) == ESP_OK && len > 1 && len <= SERVER_URL_MAX + 1) {
    out.resize(len);
    if (nvs_get_str(nvs, "server_url", &out[0], &len) == ESP_OK) out.resize(len - 1);
    else out.clear();
  }
  nvs_close(nvs);
  return out;
}

// Whether the display is claimed (flash's "claimed"); unreadable reads as claimed, so a change
// is refused rather than taken.
static bool read_claimed() {
  nvs_handle_t nvs;
  if (nvs_open("luxwx", NVS_READONLY, &nvs) != ESP_OK) return true;
  uint8_t claimed = 0;
  esp_err_t err = nvs_get_u8(nvs, "claimed", &claimed);
  nvs_close(nvs);
  if (err == ESP_ERR_NVS_NOT_FOUND) return false;
  return err != ESP_OK || claimed == 1;
}

// Whether the display is on the network named `ssid`: an address may still be the old network's.
static bool joined(const std::string &ssid) {
  wifi_ap_record_t ap = {};
  return esp_wifi_sta_get_ap_info(&ap) == ESP_OK && luxtokens_portal::field_text(ap.ssid, sizeof(ap.ssid)) == ssid;
}

using luxtokens_portal::json_escape;
using luxtokens_portal::valid_server_url;

void CaptivePortal::handle_config(AsyncWebServerRequest *request) {
  AsyncResponseStream *stream = request->beginResponseStream(ESPHOME_F("application/json"));
  stream->addHeader(ESPHOME_F("cache-control"), ESPHOME_F("public, max-age=0, must-revalidate"));
  char mac_s[18];
  const char *mac_str = get_mac_address_pretty_into_buffer(mac_s);
  std::string server = read_server_url();
  stream->printf(R"({"mac":"%s","name":"%s","server":"%s","aps":[)", mac_str, App.get_name().c_str(),
                 server.c_str());

  // Use ESPHome's WiFi component scan results — they're stored in scan_result_
  // after needs_full_scan_results_() returned true (because is_active() == true).
  // This runs on the web server's task while the main loop refills the list, so the lock is held
  // over the whole walk, and not over the send. It is real only because __init__.py requests it.
  {
    wifi::ScanResultsLock lock(wifi::global_wifi_component);
    const auto &results = wifi::global_wifi_component->get_scan_result();

    bool first = true;
    for (const auto &scan : results) {
      if (scan.get_is_hidden()) continue;
      if (!first) stream->printf(",");
      first = false;
      stream->printf(R"({"ssid":"%s","rssi":%d,"lock":%d})",
                     json_escape(scan.get_ssid()).c_str(), scan.get_rssi(),
                     scan.get_with_auth());
    }
  }
  stream->print(ESPHOME_F("]}"));
  request->send(stream);
}

void CaptivePortal::handle_scan(AsyncWebServerRequest *request) {
#ifdef USE_ESP32
  // Some radios (notably the ESP32-C6 over esp32_hosted on the P4) refuse
  // to scan while in AP-only mode — esp_wifi_scan_start returns ESP_OK but
  // the result list is empty. Switch to APSTA before scanning so the STA
  // interface exists and can drive the scan; the AP keeps serving the
  // captive portal page concurrently. Same trick as handle_wifisave below.
  wifi_mode_t current_mode;
  esp_wifi_get_mode(&current_mode);
  if (current_mode == WIFI_MODE_AP) {
    esp_wifi_set_mode(WIFI_MODE_APSTA);
    ESP_LOGI(TAG, "Switched WiFi mode AP → APSTA for scan");
  }

  // Trigger a fresh WiFi scan. The results will be processed by ESPHome's
  // WiFi component event handler and stored in scan_result_ (because
  // is_active() returns true, needs_full_scan_results_() returns true).
  wifi_scan_config_t scan_config = {};
  scan_config.show_hidden = false;
  scan_config.scan_type = WIFI_SCAN_TYPE_ACTIVE;
  scan_config.scan_time.active.min = 100;
  scan_config.scan_time.active.max = 300;

  esp_err_t err = esp_wifi_scan_start(&scan_config, true);  // blocking
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "Scan failed: %s", esp_err_to_name(err));
  }
#endif
  // Redirect to config.json which reads the (now populated) results
  this->handle_config(request);
}

void CaptivePortal::handle_wifisave(AsyncWebServerRequest *request) {
  std::string ssid = request->arg("ssid").c_str();
  std::string psk = request->arg("psk").c_str();
  // The server, when the form sends one: checked before anything is tried.
  std::string server = request->arg("server").c_str();
  // Normalised first (valid_server_url drops trailing slashes), then compared with the stored one
  // in that same form.
  if (!server.empty() && !valid_server_url(server)) {
    request->send(200, "application/json",
                  "{\"success\":false,\"error\":\"The server must be an https:// address.\"}");
    return;
  }
  std::string stored = read_server_url();
  valid_server_url(stored);
  // portal_input.h portal_server: a display with no server needs one (and may take a first one even
  // when claimed); a claimed display's server is changed only after a reset.
  auto verdict = luxtokens_portal::portal_server(server, stored, read_claimed());
  if (verdict == luxtokens_portal::PortalServer::Needed) {
    request->send(200, "application/json",
                  "{\"success\":false,\"error\":\"Enter your luxtokens server's https:// address.\"}");
    return;
  }
  if (verdict == luxtokens_portal::PortalServer::ClaimedChange) {
    request->send(200, "application/json",
                  "{\"success\":false,\"error\":\"This display is claimed. To move it to another server, "
                  "hold its button for 8 seconds to reset it first.\"}");
    return;
  }
  // The network's password is never logged: LOG_SECRET hides it only in ESPHome's dashboard, and
  // the USB log prints it in full. Its length says whether one arrived.
  ESP_LOGI(TAG, "WiFi credentials received: SSID='%s', password of %u characters", ssid.c_str(),
           (unsigned)psk.size());

  // Refused before anything is touched: a name or password its field cannot hold whole.
  wifi_config_t sta_conf = {};
  if (!luxtokens_portal::wifi_fields(ssid, psk, sta_conf.sta.ssid, sizeof(sta_conf.sta.ssid), sta_conf.sta.password,
                                     sizeof(sta_conf.sta.password))) {
    request->send(200, "application/json",
                  "{\"success\":false,\"error\":\"A network name has 1 to 32 characters, a password at most 64.\"}");
    return;
  }

  // With a saved network ESPHome keeps retrying it, and each retry writes the old settings over the
  // ones tested here. Its networks are cleared for the test (on the main loop, which owns them) and
  // the old one is put back if the test fails; with none ESPHome neither retries nor stops the
  // access point the person is on.
  auto held = std::make_shared<wifi::WiFiAP>();
  auto had = std::make_shared<bool>(false);
  auto cleared = std::make_shared<std::atomic<bool>>(false);
  // While ESPHome scans it has no network selected and get_sta() is empty: asked again until it has.
  // After 5 s the test goes on beside its retries, and the saved network is left alone.
  auto clear = [held, had, cleared]() {
    if (cleared->load()) return;
    if (wifi::global_wifi_component->has_sta()) {
      auto sta = wifi::global_wifi_component->get_sta();
      if (sta.get_ssid().empty()) return;
      *held = sta;
      *had = true;
      wifi::global_wifi_component->clear_sta();
    }
    cleared->store(true);
  };
  auto put_back = [this, held, had]() {
    this->defer([held, had]() {
      if (*had) wifi::global_wifi_component->set_sta(*held);
    });
  };
  for (int i = 0; i < 100 && !cleared->load(); i++) {
    if (i % 10 == 0) this->defer(clear);
    vTaskDelay(pdMS_TO_TICKS(50));
  }

  // Test connection before saving — ESP32 supports simultaneous AP+STA.
  // Ensure STA interface is enabled (it may have been disabled by ESPHome's
  // WiFi component when it gave up connecting and fell back to AP-only mode).
  wifi_mode_t current_mode;
  esp_wifi_get_mode(&current_mode);
  if (current_mode == WIFI_MODE_AP) {
    esp_wifi_set_mode(WIFI_MODE_APSTA);
    ESP_LOGI(TAG, "Switched WiFi mode AP → APSTA for STA test");
  }

  // Configure STA with new credentials and attempt connection.
  esp_err_t err = esp_wifi_set_config(WIFI_IF_STA, &sta_conf);
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "Failed to set STA config: %s", esp_err_to_name(err));
    put_back();
    request->send(200, "application/json", "{\"success\":false,\"error\":\"Internal error\"}");
    return;
  }

  // Disconnect current STA (if any) and reconnect with new creds
  esp_wifi_disconnect();
  err = esp_wifi_connect();
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "esp_wifi_connect failed: %s", esp_err_to_name(err));
    put_back();
    request->send(200, "application/json", "{\"success\":false,\"error\":\"Connection failed\"}");
    return;
  }

  // Poll for connection (up to 25s).
  //
  // First-attempt-fail pattern: on a fresh provision the C6 frequently
  // gets `Association Leave` from the AP a few seconds in. The ESPHome
  // wifi component normally retries via its own state machine, but
  // we've bypassed it by calling esp_wifi_connect() directly. So we
  // need to handle the retry ourselves — observe Association-Leave-
  // induced "no IP after first connect window" and call connect again.
  //
  // Strategy: at the 5s and 12s marks, if no IP yet, fire another
  // esp_wifi_connect(). Cheap if the radio is already connecting,
  // recovery if it isn't.
  //
  // We check the actual ESP-IDF STA IP rather than ESPHome's
  // is_connected() because is_connected() also requires ESPHome's
  // state machine to be in STA_CONNECTED — which never happens when
  // we bypass ESPHome with esp_wifi_connect() directly.
  bool connected = false;
  bool retry_5s_done = false;
  bool retry_12s_done = false;
  for (int i = 0; i < 100; i++) {  // 100 x 250ms = 25s
    vTaskDelay(pdMS_TO_TICKS(250));
    esp_netif_ip_info_t ip_info;
    esp_netif_t *sta_netif = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    if (sta_netif != nullptr &&
        esp_netif_get_ip_info(sta_netif, &ip_info) == ESP_OK &&
        ip_info.ip.addr != 0 && joined(ssid)) {
      ESP_LOGI(TAG, "Got IP: " IPSTR, IP2STR(&ip_info.ip));
      connected = true;
      break;
    }

    // Auto-retry connect if we're past the typical Association-Leave window
    // and still have no IP. Two retry windows give the radio more chances
    // without spamming connect() requests.
    if (i == 20 && !retry_5s_done) {  // ~5s in
      ESP_LOGW(TAG, "No IP after 5s — retrying esp_wifi_connect()");
      esp_wifi_connect();
      retry_5s_done = true;
    } else if (i == 48 && !retry_12s_done) {  // ~12s in
      ESP_LOGW(TAG, "No IP after 12s — retrying esp_wifi_connect()");
      esp_wifi_connect();
      retry_12s_done = true;
    }
  }

  if (connected) {
    ESP_LOGI(TAG, "Test connection succeeded — saving credentials");
    request->send(200, "application/json", "{\"success\":true}");

    // Defer save + reboot so the HTTP response is sent first
    this->defer([ssid, psk, server]() {
      wifi::global_wifi_component->save_wifi_sta(ssid, psk);
      // Also stash a "provisioned" flag in our own NVS namespace so the
      // state machine can detect saved-credentials state at boot WITHOUT
      // depending on esp_wifi_get_config(WIFI_IF_STA) — which hasn't been
      // pushed to IDF yet at the time our priority -10 lambda runs.
      // Stash the SSID too for use on the RECONNECTING / WIFI_AUTH_FAIL
      // screens; this is the source of truth for "what creds are saved",
      // not the C6's IDF wifi_config which lags ESPHome's preferences.
      nvs_handle_t nvs;
      if (nvs_open("luxwx", NVS_READWRITE, &nvs) == ESP_OK) {
        nvs_set_u8(nvs, "provisioned", 1);
        nvs_set_str(nvs, "saved_ssid", ssid.c_str());
        // A different server is a different luxtokens: the display forgets its id, key and
        // claim, so the key it holds is never sent to the new server, and registers there anew.
        // The power can go after any of these writes, so they go first, and the address comes
        // last, once it is marked as chosen here. A key that will not go keeps its server.
        std::string was = read_server_url();
        valid_server_url(was);
        if (!server.empty() && server != was) {
          nvs_erase_key(nvs, "device_id");
          nvs_erase_key(nvs, "api_key");
          nvs_erase_key(nvs, "claim_code");
          nvs_set_u8(nvs, "claimed", 0);
          size_t held = 0;
          if (nvs_get_str(nvs, "api_key", nullptr, &held) == ESP_ERR_NVS_NOT_FOUND) {
            nvs_set_u8(nvs, "server_set", 1);
            nvs_set_str(nvs, "server_url", server.c_str());
          } else {
            ESP_LOGE("captive_portal", "The old server's key could not be erased: server not changed");
          }
        }
        nvs_commit(nvs);
        nvs_close(nvs);
      }
      ESP_LOGI("captive_portal", "Credentials saved — rebooting");
      delay(500);
      esp_restart();
    });
  } else {
    ESP_LOGW(TAG, "Test connection failed for SSID '%s'", ssid.c_str());
    // Disconnect failed STA and restore AP-only mode so captive portal stays stable
    esp_wifi_disconnect();
    if (current_mode == WIFI_MODE_AP) {
      esp_wifi_set_mode(WIFI_MODE_AP);
    }
    // Answered first: trying the saved network again can take the radio off this phone's channel.
    request->send(200, "application/json",
                  "{\"success\":false,\"error\":\"Could not connect. Check the password and try again.\"}");
    put_back();
  }
}

void CaptivePortal::setup() {
  this->disable_loop();
}

void CaptivePortal::override_ap_ssid_() {
#ifdef USE_ESP32
  uint8_t mac[6];
  // ESP_MAC_BASE reads from efuse — always available. ESP_MAC_WIFI_STA
  // returns garbage on the C6-hosted radio when called before STA is up
  // (which is the case at boot, when this override runs in AP-only mode).
  // That used to produce "LuxWX-1000" because mac[4..5] read as 0x10,0x00.
  esp_read_mac(mac, ESP_MAC_BASE);
  char ssid[16];
  snprintf(ssid, sizeof(ssid), "luxtokens-%02X%02X", mac[4], mac[5]);

  // Read AP PIN from NVS for WPA2 password
  nvs_handle_t nvs;
  char pin[16] = "";
  if (nvs_open("luxwx", NVS_READONLY, &nvs) == ESP_OK) {
    size_t len = sizeof(pin);
    nvs_get_str(nvs, "ap_pin", pin, &len);
    nvs_close(nvs);
  }

  wifi_config_t conf;
  esp_err_t err = esp_wifi_get_config(WIFI_IF_AP, &conf);
  if (err == ESP_OK) {
    strncpy((char *)conf.ap.ssid, ssid, sizeof(conf.ap.ssid));
    conf.ap.ssid_len = strlen(ssid);
    // Set WPA2 password from NVS
    if (pin[0] != '\0') {
      strncpy((char *)conf.ap.password, pin, sizeof(conf.ap.password));
      conf.ap.authmode = WIFI_AUTH_WPA2_PSK;
    }
    err = esp_wifi_set_config(WIFI_IF_AP, &conf);
    if (err == ESP_OK) {
      ESP_LOGI(TAG, "AP SSID set to: %s (%s)", ssid, pin[0] ? "with the setup PIN" : "no setup PIN held");
    } else {
      ESP_LOGW(TAG, "Failed to set AP config: %s", esp_err_to_name(err));
    }
  }
#endif
}

void CaptivePortal::start() {
  this->base_->init();
  if (!this->initialized_) {
    this->base_->add_handler(this);
  }

  // Override AP SSID to luxtokens-{last4MAC}
  this->override_ap_ssid_();

  network::IPAddress ip = wifi::global_wifi_component->wifi_soft_ap_ip();

#if defined(USE_ESP32)
  this->dns_server_ = make_unique<DNSServer>();
  this->dns_server_->start(ip);
#elif defined(USE_ARDUINO)
  this->dns_server_ = make_unique<DNSServer>();
  this->dns_server_->setErrorReplyCode(DNSReplyCode::NoError);
  this->dns_server_->start(53, ESPHOME_F("*"), ip);
#endif

  this->initialized_ = true;
  this->active_ = true;
  this->enable_loop();
  ESP_LOGI(TAG, "luxtokens captive portal started");
}

void CaptivePortal::handleRequest(AsyncWebServerRequest *req) {
#ifdef USE_ESP32
  char url_buf[AsyncWebServerRequest::URL_BUF_SIZE];
  StringRef url = req->url_to(url_buf);
#else
  const auto &url = req->url();
#endif
  if (url == ESPHOME_F("/config.json")) {
    this->handle_config(req);
    return;
  } else if (url == ESPHOME_F("/scan")) {
    this->handle_scan(req);
    return;
  } else if (url == ESPHOME_F("/wifisave")) {
    this->handle_wifisave(req);
    return;
  }

  auto *response = req->beginResponse(200, ESPHOME_F("text/html"), INDEX_GZ, sizeof(INDEX_GZ));
  response->addHeader(ESPHOME_F("Content-Encoding"), ESPHOME_F("gzip"));
  req->send(response);
}

CaptivePortal::CaptivePortal(web_server_base::WebServerBase *base) : base_(base) { global_captive_portal = this; }
float CaptivePortal::get_setup_priority() const {
  return setup_priority::WIFI + 1.0f;
}
void CaptivePortal::dump_config() { ESP_LOGCONFIG(TAG, "luxtokens Captive Portal:"); }

CaptivePortal *global_captive_portal = nullptr;

}  // namespace captive_portal
}  // namespace esphome
#endif
