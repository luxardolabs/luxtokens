// usage_worker.h: the reads' queue and how an answer is taken or refused (the task itself is the
// device's). Run with `make unit`.
#include <cstdio>
#include <string>

#include "../common/d1001/usage_worker.h"

using namespace luxtokens_net;

static int failures = 0;

#define EXPECT(cond, what)            \
  do {                                \
    if (!(cond)) {                    \
      std::printf("FAIL %s\n", what); \
      failures++;                     \
    }                                 \
  } while (0)

static UsageRequest req(const std::string &url, int *hit, int tag) {
  UsageRequest r;
  r.url = url;
  r.max_len = 1000;
  r.done = [hit, tag](const UsageResult &) { *hit = tag; };
  return r;
}

int main() {
  // An answer taken or refused as the fetch scripts log it.
  EXPECT(usage_refusal(200, 500, 1000, 500).empty(), "a whole 200 answer within the limit is taken");
  EXPECT(usage_refusal(503, 500, 1000, 500) == "HTTP 503", "another status: HTTP <status>");
  EXPECT(usage_refusal(200, 0, 1000, 0) == "HTTP 200", "an answer that names no length");
  EXPECT(usage_refusal(200, 1001, 1000, 1001) == "HTTP 200", "an answer past the page's limit");
  EXPECT(usage_refusal(200, 1000, 1000, 1000).empty(), "an answer at the limit is taken");
  EXPECT(usage_refusal(200, 500, 1000, 499) == "short answer", "fewer bytes than it named");

  // A request that takes any status: read when it names its length within the limit.
  EXPECT(usage_shortfall(500, 1000, 500).empty(), "a whole answer");
  EXPECT(usage_shortfall(500, 1000, 499) == "short answer", "fewer bytes than it named");
  EXPECT(usage_shortfall(0, 1000, 0).empty() && usage_shortfall(1001, 1000, 0).empty(),
         "no length, or past the limit: not read, and no failure (its status stands)");

  UsageResult ok;
  EXPECT(ok.ok(), "a result with no failure is an answer");
  UsageResult bad;
  bad.failure = "dns error";
  EXPECT(!bad.ok(), "a result with a failure is none");

  // A failure as it is reported: why, which read, how long, over what connection.
  bad.took_ms = 312;
  bad.connection = "new connection";
  EXPECT(read_failure("month", bad.failure, bad) == "dns error [month, 312 ms, new connection]", "a failed read's report");
  EXPECT(read_failure("month", "reads queued past the limit", UsageResult{}) ==
             "reads queued past the limit [month, 0 ms, no connection]", "a read never made");

  // The queue: in order; a URL already waiting takes the newest callback, in its place.
  {
    UsageQueue q;
    int a = 0, b = 0;
    EXPECT(q.push(req("/overview", &a, 1)) && q.push(req("/hosts?span=6h", &b, 1)), "two reads queued");
    EXPECT(q.push(req("/overview", &a, 2)), "the same URL again is taken");
    EXPECT(q.waiting.size() == 2, "and read once");
    UsageRequest out;
    EXPECT(q.take(out) && out.url == "/overview", "first in, first read");
    out.done(UsageResult{});
    EXPECT(a == 2, "with the newest callback");
    EXPECT(q.take(out) && out.url == "/hosts?span=6h", "then the next");
    EXPECT(!q.take(out), "then none");
  }

  // A request with a body is always sent: two telemetry reports are two requests.
  {
    UsageQueue q;
    int x = 0;
    UsageRequest a = req("/telemetry", &x, 1), b = req("/telemetry", &x, 2);
    a.body = "{\"n\":1}";
    b.body = "{\"n\":2}";
    EXPECT(q.push(std::move(a)) && q.push(std::move(b)) && q.waiting.size() == 2, "both sent");
    UsageRequest read = req("/telemetry", &x, 3);
    EXPECT(q.push(std::move(read)) && q.waiting.size() == 3, "a read never takes a sent body's place");
  }

  // A full queue refuses another URL, and still takes one already waiting.
  {
    UsageQueue q;
    q.limit = 2;
    int x = 0;
    EXPECT(q.push(req("/a", &x, 1)) && q.push(req("/b", &x, 1)), "up to the limit");
    EXPECT(!q.push(req("/c", &x, 1)), "past it: refused");
    EXPECT(q.push(req("/a", &x, 3)) && q.waiting.size() == 2, "a URL already waiting: taken in its place");
  }

  if (failures) {
    std::printf("test_usage_worker: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("usage_worker: all passed\n");
  return 0;
}
