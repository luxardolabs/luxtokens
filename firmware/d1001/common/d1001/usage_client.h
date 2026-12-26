// The usage reads' HTTP client (fetch_*.yaml): one ESP-IDF client held open between reads
// (keep-alive), so a page's read reuses the server connection instead of setting up TLS again, the
// handshake that held the loop for about 600 ms on every read through ESPHome's http_request (it
// makes a client per request). It answers as http_request's container does (status_code,
// content_length, read, end), so each fetch script checks status and size as before. A connection
// the server has dropped is reopened once, at once. ESP-IDF's timeout is of each wait on the socket,
// so an answer that trickles in never meets it: `abort`, from the loop, ends a request that has run
// past the worker's deadline, once its connection is open (connecting has ESP-IDF's timeout alone).
// Redirects are never followed: the client would
// send the display's key on to the new host. A response not read to its end closes the connection,
// so the next read starts clean. Used only by the usage task (usage_worker.h), off the loop, so a
// read waits on the network without holding anything else. Device only (ESP-IDF).
#pragma once

#include <cstdint>
#include <memory>
#include <string>

#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_timer.h"
#include "esphome/core/log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "lwip/sockets.h"

namespace luxtokens_net {

static const int USAGE_TIMEOUT_MS = 10000;

class UsageClient;

// One answer, read through the held connection; `end` hands the connection back.
class UsageResponse {
 public:
  int status_code = 0;
  size_t content_length = 0;  // 0 when the answer names none (chunked): the fetch scripts refuse it

  explicit UsageResponse(UsageClient *owner) : owner_(owner) {}
  ~UsageResponse() { end(); }
  int read(uint8_t *buf, size_t max);
  void end();

 private:
  UsageClient *owner_;
  size_t read_ = 0;
  bool ended_ = false;
};

class UsageClient {
 public:
  int timeout_ms = USAGE_TIMEOUT_MS;  // set before the first request
  // What the last request went over, for its failure's report (usage_worker.h read_failure): a new
  // connection, the one held open, or the held one and then a new one. The usage task's alone.
  const char *connection = "no connection";

  // `method` (GET, POST or PATCH) `url` with the display's key (none when empty) and a JSON `body`
  // (none when empty), written after the headers: the response once its headers are in, or nullptr
  // when no connection answered (net_failure.h failure_detail says why).
  std::unique_ptr<UsageResponse> request(const char *method, const std::string &url, const std::string &key,
                                         const std::string &body) {
    std::string origin = origin_of(url);
    if (client_ != nullptr && origin != origin_) drop();
    connection = "no connection";
    if (client_ == nullptr && !open_client(url)) return nullptr;
    origin_ = origin;
    esp_http_client_set_url(client_, url.c_str());
    esp_http_client_set_method(client_, http_method(method));
    if (body.empty()) {
      esp_http_client_delete_header(client_, "Content-Type");
    } else {
      esp_http_client_set_header(client_, "Content-Type", "application/json");
    }
    if (key.empty()) {
      esp_http_client_delete_header(client_, "Authorization");
    } else {
      esp_http_client_set_header(client_, "Authorization", ("Bearer " + key).c_str());
    }
    auto response = std::unique_ptr<UsageResponse>(new UsageResponse(this));
    // A held connection the server has closed or reset fails at once on its first use: reopened
    // once. One that took about a whole timeout to fail (a slow or unreachable server) is not tried
    // again, so a read waits one timeout at most.
    for (int attempt = 0; attempt < 2; attempt++) {
      bool reused = connected_;
      connection = attempt > 0 ? "held, then new connection" : reused ? "held connection" : "new connection";
      const int64_t began = esp_timer_get_time();
      publish(-1);
      // The client keeps the body bytes that came with an answer's headers until they are read, past
      // a close: an answer refused unread (a proxy's 502 page) would lead the next one read, and one
      // read in part fails its assert.
      esp_http_client_clear_response_buffer(client_);
      bool opened = esp_http_client_open(client_, (int) body.size()) == ESP_OK;
      if (opened) publish(esp_http_client_get_socket(client_));
      if (opened && !body.empty()) {
        opened = esp_http_client_write(client_, body.data(), (int) body.size()) == (int) body.size();
      }
      int64_t headers = opened ? esp_http_client_fetch_headers(client_) : -1;
      if (opened && headers >= 0 && esp_http_client_get_status_code(client_) > 0) {
        connected_ = true;
        response->status_code = esp_http_client_get_status_code(client_);
        int64_t len = esp_http_client_get_content_length(client_);
        response->content_length = len > 0 ? (size_t) len : 0;
        ESP_LOGD("usage", "%s connection: HTTP %d", reused ? "held" : "new", response->status_code);
        return response;
      }
      close();
      if (!reused || esp_timer_get_time() - began >= (timeout_ms - 500) * 1000LL) break;
    }
    return nullptr;
  }

  // From any task: ends the request on the open connection. Its blocked read then fails, as if the
  // server had closed (lwIP wakes a reader on shutdown).
  void abort() {
    xSemaphoreTake(socket_mutex_, portMAX_DELAY);
    if (socket_ >= 0) shutdown(socket_, SHUT_RDWR);
    xSemaphoreGive(socket_mutex_);
  }

 private:
  friend class UsageResponse;
  esp_http_client_handle_t client_ = nullptr;
  std::string origin_;
  bool connected_ = false;
  // The open connection's socket, -1 from before it is closed: its number may then be another's.
  SemaphoreHandle_t socket_mutex_ = xSemaphoreCreateMutex();
  int socket_ = -1;

  void publish(int socket) {
    xSemaphoreTake(socket_mutex_, portMAX_DELAY);
    socket_ = socket;
    xSemaphoreGive(socket_mutex_);
  }

  static esp_http_client_method_t http_method(const char *m) {
    std::string s = m == nullptr ? "GET" : m;
    if (s == "POST") return HTTP_METHOD_POST;
    if (s == "PATCH") return HTTP_METHOD_PATCH;
    return HTTP_METHOD_GET;
  }

  // scheme://host[:port], the part a held connection is for.
  static std::string origin_of(const std::string &url) {
    size_t start = url.find("://");
    start = start == std::string::npos ? 0 : start + 3;
    return url.substr(0, url.find('/', start));
  }

  bool open_client(const std::string &url) {
    esp_http_client_config_t config = {};
    config.url = url.c_str();
    config.method = HTTP_METHOD_GET;
    config.timeout_ms = timeout_ms;
    config.keep_alive_enable = true;
    config.disable_auto_redirect = true;
    config.crt_bundle_attach = esp_crt_bundle_attach;
    config.buffer_size = 2048;
    config.buffer_size_tx = 1024;  // the trends query with its filters, and the key
    client_ = esp_http_client_init(&config);
    connected_ = false;
    return client_ != nullptr;
  }

  // The connection closed; the client kept for the next read.
  void close() {
    publish(-1);
    if (client_ != nullptr) esp_http_client_close(client_);
    connected_ = false;
  }

  // The client itself gone (another server).
  void drop() {
    close();
    if (client_ != nullptr) esp_http_client_cleanup(client_);
    client_ = nullptr;
  }
};

inline int UsageResponse::read(uint8_t *buf, size_t max) {
  int n = esp_http_client_read(owner_->client_, (char *) buf, (int) max);
  if (n > 0) read_ += (size_t) n;
  return n;
}

inline void UsageResponse::end() {
  if (ended_) return;
  ended_ = true;
  // Only an answer read to its end leaves the connection ready for the next request.
  if (status_code != 200 || content_length == 0 || read_ != content_length) owner_->close();
}

inline UsageClient &usage_client() {
  static UsageClient c;
  return c;
}

}  // namespace luxtokens_net
