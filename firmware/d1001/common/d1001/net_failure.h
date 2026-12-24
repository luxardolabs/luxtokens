// Why an HTTP request got no response, for log_error's detail: "dns error"
// when the URL's host does not resolve, else "connection error". The
// http_request client returns no response for either, so the host is looked
// up again once the request has failed. Device only (lwIP).
#pragma once
#include <string>
#include "lwip/netdb.h"

namespace luxwx_net {

inline std::string failure_detail(const std::string &url) {
  size_t start = url.find("://");
  start = (start == std::string::npos) ? 0 : start + 3;
  size_t end = url.find_first_of(":/", start);
  std::string host = url.substr(start, end == std::string::npos ? std::string::npos : end - start);
  if (host.empty()) return "connection error";
  struct addrinfo hints = {};
  hints.ai_family = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;
  struct addrinfo *res = nullptr;
  int rc = lwip_getaddrinfo(host.c_str(), nullptr, &hints, &res);
  if (res != nullptr) lwip_freeaddrinfo(res);
  return (rc != 0) ? "dns error" : "connection error";
}

}  // namespace luxwx_net
