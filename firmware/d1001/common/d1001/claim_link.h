// The claim screen's two links (page_claim.yaml, filled by render_screen in base-d1001.yaml): the
// QR opens <server>/admin/devices/claim/<code>, the code in the path, because the sign-in a
// signed-out phone goes through carries a page's path and never its query (docs/API.md
// "Claiming"); the label under it is the link a person types, the server without its scheme.
// Plain C++, checked by tests/test_claim_link.cpp.
#pragma once

#include <string>

namespace luxtokens_ui {

inline std::string claim_qr_url(const std::string &api_base, const std::string &code) {
  return api_base + "/admin/devices/claim/" + code;
}

inline std::string claim_typed_link(const std::string &api_base) {
  std::string host = api_base;
  size_t scheme = host.find("://");
  if (scheme != std::string::npos) host = host.substr(scheme + 3);
  return host + "/admin/devices/claim";
}

}  // namespace luxtokens_ui
