// Plain-TCP stand-in for ESP-IDF's esp_http_client (http://127.0.0.1:port only), over real sockets.
// Follows the documented contract: timeout_ms bounds each socket wait; open() connects when not
// connected, sends the request line and headers, and returns an error when that write fails;
// fetch_headers returns <0 on a closed connection, -ESP_ERR_HTTP_EAGAIN on a timeout. Body bytes that
// arrive with the headers are kept until they are read or cleared, by later requests too, as
// http_on_body keeps them (esp_http_client.c), with its assert.
#pragma once
#include <algorithm>
#include <arpa/inet.h>
#include <cassert>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
typedef int esp_err_t;
#define ESP_OK 0
#define ESP_FAIL -1
#define ESP_ERR_HTTP_EAGAIN 0x7007
#define ESP_ERR_HTTP_WRITE_DATA 0x7003
#define ESP_ERR_HTTP_CONNECT 0x7002
enum esp_http_client_method_t { HTTP_METHOD_GET, HTTP_METHOD_POST, HTTP_METHOD_PATCH };
struct esp_http_client_config_t { const char *url; esp_http_client_method_t method; int timeout_ms; bool keep_alive_enable, disable_auto_redirect; int (*crt_bundle_attach)(void *); int buffer_size, buffer_size_tx; };
struct Cli { int fd = -1, port = 0, timeout = 0, status = 0; int64_t len = -1, left = 0; std::string path, buf, kept; size_t taken = 0; std::map<std::string, std::string> h; esp_http_client_method_t m; };
typedef Cli *esp_http_client_handle_t;
inline int esp_http_client_set_url(Cli *c, const char *u) { std::string s = u; size_t p = s.find("://") + 3, k = s.find(':', p), e = s.find('/', p);
  c->port = atoi(s.substr(k + 1, e - k - 1).c_str()); c->path = s.substr(e); return 0; }
inline Cli *esp_http_client_init(const esp_http_client_config_t *g) { Cli *c = new Cli; c->timeout = g->timeout_ms; esp_http_client_set_url(c, g->url); return c; }
inline int esp_http_client_set_method(Cli *c, esp_http_client_method_t m) { c->m = m; return 0; }
inline int esp_http_client_set_header(Cli *c, const char *k, const char *v) { c->h[k] = v; return 0; }
inline int esp_http_client_delete_header(Cli *c, const char *k) { c->h.erase(k); return 0; }
inline int esp_http_client_close(Cli *c) { if (c->fd >= 0) close(c->fd); c->fd = -1; c->buf.clear(); return 0; }
inline int esp_http_client_clear_response_buffer(Cli *c) { c->kept.clear(); c->taken = 0; return ESP_OK; }
inline int esp_http_client_cleanup(Cli *c) { esp_http_client_close(c); delete c; return 0; }
inline int esp_http_client_write(Cli *c, const char *d, int n) { return (int) send(c->fd, d, n, MSG_NOSIGNAL); }
inline int esp_http_client_open(Cli *c, int body) {
  if (c->fd < 0) { c->fd = socket(AF_INET, SOCK_STREAM, 0); sockaddr_in a = {}; a.sin_family = AF_INET; a.sin_port = htons(c->port); a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(c->fd, (sockaddr *) &a, sizeof a) != 0) { esp_http_client_close(c); return ESP_ERR_HTTP_CONNECT; } }
  static const char *N[] = {"GET", "POST", "PATCH"}; std::string r = std::string(N[c->m]) + " " + c->path + " HTTP/1.1\r\nHost: x\r\nContent-Length: " + std::to_string(body) + "\r\n";
  for (auto &p : c->h) r += p.first + ": " + p.second + "\r\n"; r += "\r\n";
  return esp_http_client_write(c, r.data(), (int) r.size()) == (int) r.size() ? ESP_OK : ESP_ERR_HTTP_WRITE_DATA; }
inline int sock_wait_read(Cli *c, char *b, int n) { pollfd p = {c->fd, POLLIN, 0}; int r = poll(&p, 1, c->timeout); if (r == 0) return -ESP_ERR_HTTP_EAGAIN; r = (int) recv(c->fd, b, n, 0); return r > 0 ? r : -1; }
inline int64_t esp_http_client_fetch_headers(Cli *c) { size_t e; char b[2048]; c->status = 0; c->len = -1;
  while ((e = c->buf.find("\r\n\r\n")) == std::string::npos) { int n = sock_wait_read(c, b, sizeof b); if (n < 0) return n; c->buf.append(b, n); }
  std::string h = c->buf.substr(0, e); c->buf.erase(0, e + 4); c->status = atoi(h.c_str() + 9); size_t k = h.find("Content-Length: "); if (k != std::string::npos) c->len = atoll(h.c_str() + k + 16);
  c->left = c->len;
  if (const size_t early = (size_t) std::min<int64_t>(std::max<int64_t>(c->left, 0), (int64_t) c->buf.size())) {
    assert(c->taken == 0);  // res_buffer->orig_raw_data == res_buffer->raw_data
    c->kept.append(c->buf, 0, early); c->buf.erase(0, early); c->left -= (int64_t) early; }
  return c->len < 0 ? 0 : c->len; }
inline int esp_http_client_get_socket(Cli *c) { return c->fd; }
inline int esp_http_client_get_status_code(Cli *c) { return c->status; }
inline int64_t esp_http_client_get_content_length(Cli *c) { return c->len; }
// As ESP-IDF's: what is kept first, then it loops until it has all it was asked for, or a wait fails.
inline int esp_http_client_read(Cli *c, char *b, int n) {
  int got = std::min<int>(n, (int) (c->kept.size() - c->taken));
  memcpy(b, c->kept.data() + c->taken, got);
  c->taken += got;
  if (c->taken == c->kept.size()) esp_http_client_clear_response_buffer(c);
  while (got < n && c->left > 0) {
    int g = sock_wait_read(c, b + got, (int) std::min<int64_t>(n - got, c->left));
    if (g < 0) return got > 0 ? got : g;
    c->left -= g;
    got += g;
  }
  return got;
}
