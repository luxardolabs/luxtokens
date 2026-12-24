// LAST REQUESTS (page_requests.yaml): GET /api/v1/usage/requests as the web page's "last requests"
// ticker draws it (app/templates/web/partials/panel.html, dashboard_view_service._ticker), newest
// first, and the detail a tap on a request opens. Plain C++ with no LVGL, checked by
// tests/test_requests_view.cpp.
#pragma once

#include <cmath>
#include <string>
#include <vector>

#include "usage_format.h"

namespace luxtokens_ui {

// The most requests the page asks for and keeps: the rows it has room for.
static const size_t REQUESTS_MAX = 21;

struct Request {
  std::string at, model, host, repo;
  double usd = NAN, output_tokens = NAN, duration_ms = NAN, context_tokens = NAN;
};

// The last GET /usage/requests read and the open detail (kept here, as sessions_read()).
struct RequestsRead {
  std::vector<Request> requests;
  std::string read_at;
  bool stale = false;
  std::string detail_key;  // request_key of the request whose detail is open; empty when none is
};

inline RequestsRead &requests_read() {
  static RequestsRead r;
  return r;
}

// A request has no id in the answer: its time, host, repo and model name it well enough to find
// it again in the next answer.
inline std::string request_key(const Request &r) {
  return r.at + "|" + r.host + "|" + r.repo + "|" + r.model;
}

inline int find_request(const std::vector<Request> &requests, const std::string &key) {
  for (size_t i = 0; i < requests.size(); i++) {
    if (request_key(requests[i]) == key) return (int)i;
  }
  return -1;
}

struct TickerRow {
  std::string time, model, host, repo, context, out, secs, cost;
  int model_colour = 5;
};

// One row per request, as the web page's ticker: local HH:MM, model name, host's first name, repo,
// context (ktokens), output tokens (count), seconds, cost (usd_fine).
inline std::vector<TickerRow> ticker_rows(const std::vector<Request> &requests, int tz_offset_minutes) {
  std::vector<TickerRow> out;
  for (const Request &r : requests) {
    TickerRow t;
    std::string hhmm = local_hhmm(r.at, tz_offset_minutes);
    t.time = hhmm.empty() ? UNKNOWN : hhmm;
    t.model = model_name(r.model);
    t.model_colour = model_color(r.model);
    t.host = host_short(r.host);
    t.repo = r.repo;
    t.context = ktokens(r.context_tokens);
    t.out = count(r.output_tokens);
    t.secs = secs(r.duration_ms);
    t.cost = usd_fine(r.usd);
    out.push_back(t);
  }
  return out;
}

// The detail: what the row cuts short, in full.
inline std::vector<std::pair<std::string, std::string>> request_detail(const Request &r, long long now,
                                                                      int tz_offset_minutes) {
  long long at = 0;
  bool known = iso_epoch(r.at, &at);
  std::string took = secs(r.duration_ms);
  return {
      {"model", r.model.empty() ? std::string(UNKNOWN) : r.model},
      {"host", r.host},
      {"repo", r.repo},
      {"at", known ? local_hhmm_at(at, tz_offset_minutes) + " · " + age(now - at) + " ago"
                   : std::string(UNKNOWN)},
      {"context", ktokens(r.context_tokens)},
      {"output", count(r.output_tokens) + (sane_count(r.output_tokens) ? " tokens" : "")},
      {"took", took + (sane_count(r.duration_ms) ? " s" : "")},
      {"cost", usd_fine(r.usd)},
  };
}

}  // namespace luxtokens_ui
