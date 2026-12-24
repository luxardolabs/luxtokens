// claim_link.h: the claim screen's QR opens <server>/admin/devices/claim/<code>, the code in the
// path, so a phone that is not signed in keeps it through the sign-in (which carries a page's
// path, never its query; docs/API.md "Claiming"). The link printed under it is the server without
// its scheme. Run with `make unit`.
#include <cstdio>
#include <string>

#include "../common/d1001/claim_link.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got \"%s\", want \"%s\"\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

int main() {
  expect(claim_qr_url("https://tokens.example.com", "AB23CD"),
         "https://tokens.example.com/admin/devices/claim/AB23CD", "the code in the path");
  expect(claim_qr_url("http://10.0.0.5:8000", "XYZ789"),
         "http://10.0.0.5:8000/admin/devices/claim/XYZ789", "a server with a port");
  expect(claim_typed_link("https://tokens.example.com"), "tokens.example.com/admin/devices/claim",
         "the typed link drops the scheme");
  expect(claim_typed_link("tokens.example.com"), "tokens.example.com/admin/devices/claim",
         "a server with no scheme");
  if (failures) return 1;
  std::printf("claim_link: ok\n");
  return 0;
}
