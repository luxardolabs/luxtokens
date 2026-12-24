// requests_view.h builds LAST REQUESTS' rows and a request's detail as the web page's ticker does
// (dashboard_view_service._ticker). Run with `make unit`.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "../common/d1001/requests_view.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

static void expect_n(long long got, long long want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %lld, want %lld\n", what, got, want);
    failures++;
  }
}

// 2026-12-04T17:45:21Z.
static const long long NOW = 1796406321LL;

static Request request(const char *at, const char *model, double usd) {
  Request r;
  r.at = at;
  r.model = model;
  r.host = "host10.example.net";
  r.repo = "luxtokens";
  r.usd = usd;
  r.output_tokens = 1124;
  r.duration_ms = 6100;
  r.context_tokens = 145000;
  return r;
}

int main() {
  clock_12h() = false;  // the 24h form; test_usage_format checks the 12h one too
  std::vector<Request> rs = {request("2026-12-04T17:45:09.512Z", "claude-opus-5-5", 0.0983),
                             request("2026-12-04T17:44:51Z", "claude-haiku-5-5", 1.2044)};
  auto rows = ticker_rows(rs, -360);
  expect_n(rows.size(), 2, "a row per request");
  expect(rows[0].time, "11:45", "local HH:MM");
  expect(rows[0].model, "opus-5-5", "model name");
  expect_n(rows[0].model_colour, 1, "opus colour");
  expect_n(rows[1].model_colour, 3, "haiku colour");
  expect(rows[0].host, "host10", "host short");
  expect(rows[0].repo, "luxtokens", "repo");
  expect(rows[0].context, "145.0k", "context");
  expect(rows[0].out, "1,124", "output tokens");
  expect(rows[0].secs, "6.1", "seconds");
  expect(rows[0].cost, "$0.098", "cost to a tenth of a cent");
  expect(rows[1].cost, "$1.204", "cost rounds as the web page");

  // Unknown figures and a time that does not parse show as –.
  Request dirty = request("soon", "claude-opus-5-5", NAN);
  dirty.output_tokens = NAN;
  dirty.duration_ms = NAN;
  dirty.context_tokens = NAN;
  rows = ticker_rows({dirty}, 0);
  expect(rows[0].time, "–", "unparsed time");
  expect(rows[0].cost, "–", "unknown cost");
  expect(rows[0].out, "–", "unknown output");
  expect(rows[0].secs, "–", "unknown seconds");
  expect(rows[0].context, "–", "unknown context");

  // The detail.
  auto detail = request_detail(rs[0], NOW, -360);
  expect(detail[0].second, "claude-opus-5-5", "detail whole model");
  expect(detail[1].second, "host10.example.net", "detail whole host");
  expect(detail[3].second, "11:45 · 12s ago", "detail time and age");
  expect(detail[4].second, "145.0k", "detail context");
  expect(detail[5].second, "1,124 tokens", "detail output");
  expect(detail[6].second, "6.1 s", "detail took");
  expect(detail[7].second, "$0.098", "detail cost");
  auto unknown = request_detail(dirty, NOW, 0);
  expect(unknown[3].second, "–", "detail unparsed time");
  expect(unknown[5].second, "–", "detail unknown output, no unit");
  expect(unknown[6].second, "–", "detail unknown took, no unit");

  // The open detail follows its request into the next answer, and closes once it scrolled off.
  std::string key = request_key(rs[1]);
  std::vector<Request> next = {request("2026-12-04T17:45:30Z", "claude-opus-5-5", 0.2), rs[0], rs[1]};
  expect_n(find_request(next, key), 2, "found again");
  expect_n(find_request({rs[0]}, key), -1, "gone");
  // Two requests a second apart on one host are told apart.
  expect_n(request_key(rs[0]) == request_key(rs[1]), 0, "keys differ");

  if (failures) {
    std::printf("test_requests_view: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("requests_view: all passed\n");
  return 0;
}
