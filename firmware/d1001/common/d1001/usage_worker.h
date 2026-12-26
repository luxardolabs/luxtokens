// The display's requests to its server off the loop (ADR-003: no request holds the loop). A page's
// fetch script (usage_fetch), the settings read, telemetry and a settings save (usage_request) hand
// their request over and return at once; a task of its own (core 0, beside the WiFi link) makes it
// through the held HTTPS connection (usage_client.h) and reads the answer, while the loop goes on
// drawing and taking touch. The answer comes back to the loop (usage_deliver, run by an interval),
// where the caller's callback parses it and paints: LVGL and the display's state are the loop's
// alone. The queue and the reading of an answer are plain C++, checked by
// tests/test_usage_worker.cpp; the task is the device's. Registration and the claim poll stay on
// the loop: they run on status pages that neither move nor take touch, and the loop runs between the
// claim poll's requests.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <string>
#include <utility>

namespace luxtokens_net {

// An answer, or why there is none: `failure` empty means `body` is the whole 200 answer.
struct UsageResult {
  int status = 0;
  std::string body;
  std::string failure;
  uint32_t took_ms = 0;  // from the request's start to its answer's end, or to its failure
  const char *connection = "no connection";  // usage_client.h connection; as here when none was tried
  bool ok() const { return failure.empty(); }
};

// A failed read as it is reported (log_error's detail): why, which read, how long it took and what
// connection it went over, "connection error [month, 312 ms, new connection]". The screen says the
// why alone (status_line.h said_why).
inline std::string read_failure(const std::string &read, const std::string &why, const UsageResult &res) {
  return why + " [" + read + ", " + std::to_string(res.took_ms) + " ms, " + res.connection + "]";
}

using UsageDone = std::function<void(const UsageResult &)>;

struct UsageRequest {
  std::string url, key;
  size_t max_len = 0;  // the largest answer the caller takes
  UsageDone done;
  const char *method = "GET";
  std::string body;    // a JSON body, or none
  bool only_200 = true;  // a usage read: only a whole 200 answer is one (usage_refusal)
};

// Why an answer is refused, as the fetch scripts log it (empty: taken): "HTTP <status>" for a status
// other than 200, an answer that names no length or one past `max_len`; "short answer" when fewer
// bytes came than it named.
inline std::string usage_refusal(int status, size_t content_length, size_t max_len, size_t got) {
  if (status != 200 || content_length == 0 || content_length > max_len) return "HTTP " + std::to_string(status);
  if (got != content_length) return "short answer";
  return "";
}

// Why a request that takes any status fails (empty: answered): only an answer that names its
// length, within `max_len`, is read, and then "short answer" when fewer bytes came. Its status is
// the caller's to judge.
inline std::string usage_shortfall(size_t content_length, size_t max_len, size_t got) {
  if (content_length == 0 || content_length > max_len) return "";
  return got == content_length ? "" : "short answer";
}

// The requests waiting for the task. A read (no body) of a URL already waiting takes its place (the
// newest callback answers): a page asked twice before its first read started is read once. A
// request with a body is always sent.
struct UsageQueue {
  std::deque<UsageRequest> waiting;
  size_t limit = 8;

  // False when the queue is full: the request is not made.
  bool push(UsageRequest r) {
    for (UsageRequest &w : waiting) {
      if (w.url == r.url && w.body.empty() && r.body.empty()) {
        w = std::move(r);
        return true;
      }
    }
    if (waiting.size() >= limit) return false;
    waiting.push_back(std::move(r));
    return true;
  }
  bool take(UsageRequest &out) {
    if (waiting.empty()) return false;
    out = std::move(waiting.front());
    waiting.pop_front();
    return true;
  }
};

}  // namespace luxtokens_net

#ifdef USE_ESP32
#include <vector>

#include "esp_timer.h"
#include "esphome/core/log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "net_failure.h"
#include "usage_client.h"

namespace luxtokens_net {

// The task's stack: an HTTPS request through mbedTLS, in internal RAM.
static const uint32_t USAGE_TASK_STACK = 12288;
// The longest a whole request may run (ms), headers and body: past it the loop ends it, so an answer
// that trickles in fails, its page says stale and the reads behind it go on. Well past the slowest
// answer a page has taken (4.2 s) and a stall's two timeouts (20 s).
static const uint32_t USAGE_DEADLINE_MS = 45000;

class UsageWorker {
 public:
  // The lock exists from the start: the loop delivers and asks whether the task is idle before any
  // request has started it.
  UsageWorker() : mutex_(xSemaphoreCreateMutex()) {}

  uint32_t deadline_ms = USAGE_DEADLINE_MS;

  // Queue a read; `done` runs on the loop with its answer. A full queue answers at once, failed.
  void fetch(UsageRequest r) {
    start();
    UsageDone done = r.done;
    bool queued;
    {
      Lock l(mutex_);
      queued = queue_.push(std::move(r));
    }
    if (!queued) {
      UsageResult r;
      r.failure = "reads queued past the limit";
      Lock l(mutex_);
      finished_.push_back({std::move(done), std::move(r)});
      return;
    }
    xTaskNotifyGive(task_);
  }

  // On the loop: ends a request past its deadline, then each finished read's callback, in the order
  // they finished.
  void deliver() {
    std::vector<std::pair<UsageDone, UsageResult>> ready;
    {
      Lock l(mutex_);
      ready.swap(finished_);
      if (busy_ && (esp_timer_get_time() - began_) / 1000 > deadline_ms) usage_client().abort();
    }
    for (auto &f : ready) {
      if (f.first) f.first(f.second);
    }
  }

  // Nothing waiting, in flight or waiting to be delivered.
  bool idle() {
    Lock l(mutex_);
    return queue_.waiting.empty() && !busy_ && finished_.empty();
  }

 private:
  struct Lock {
    SemaphoreHandle_t m;
    explicit Lock(SemaphoreHandle_t m_) : m(m_) { xSemaphoreTake(m, portMAX_DELAY); }
    ~Lock() { xSemaphoreGive(m); }
  };

  SemaphoreHandle_t mutex_;
  TaskHandle_t task_ = nullptr;
  UsageQueue queue_;
  std::vector<std::pair<UsageDone, UsageResult>> finished_;
  bool busy_ = false;
  int64_t began_ = 0;  // when the request in flight was taken up (esp_timer)

  void start() {
    if (task_ != nullptr) return;
    xTaskCreatePinnedToCore(&UsageWorker::run, "usage", USAGE_TASK_STACK, this, 5, &task_, 0);
  }

  static void run(void *self) { static_cast<UsageWorker *>(self)->loop(); }

  void loop() {
    for (;;) {
      UsageRequest req;
      bool have;
      {
        Lock l(mutex_);
        have = queue_.take(req);
        busy_ = have;
        began_ = esp_timer_get_time();
      }
      if (!have) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        continue;
      }
      const uint32_t started = (uint32_t) (esp_timer_get_time() / 1000);
      UsageResult res = read(req);
      // How long the read took off the loop, and the least of the task's stack it has left free.
      ESP_LOGD("usage", "read in %u ms on the usage task, %u bytes of its stack never used",
               (unsigned) ((uint32_t) (esp_timer_get_time() / 1000) - started),
               (unsigned) (uxTaskGetStackHighWaterMark(nullptr) * sizeof(StackType_t)));
      Lock l(mutex_);
      finished_.push_back({std::move(req.done), std::move(res)});
      busy_ = false;
    }
  }

  static UsageResult read(const UsageRequest &req) {
    UsageResult res;
    const int64_t began = esp_timer_get_time();
    auto response = usage_client().request(req.method, req.url, req.key, req.body);
    res.took_ms = (uint32_t) ((esp_timer_get_time() - began) / 1000);
    res.connection = usage_client().connection;
    if (response == nullptr) {
      res.failure = luxwx_net::failure_detail(req.url);
      return res;
    }
    res.status = response->status_code;
    const size_t len = response->content_length;
    if (req.only_200) {
      res.failure = usage_refusal(res.status, len, req.max_len, len);
      if (!res.failure.empty()) return res;
    } else if (len == 0 || len > req.max_len) {
      return res;  // its status alone
    }
    res.body.resize(len);
    size_t pos = 0;
    while (pos < len) {
      int n = response->read((uint8_t *) (&res.body[0] + pos), len - pos);
      if (n <= 0) break;
      pos += (size_t) n;
    }
    response->end();
    res.took_ms = (uint32_t) ((esp_timer_get_time() - began) / 1000);
    res.failure = req.only_200 ? usage_refusal(res.status, len, req.max_len, pos) : usage_shortfall(len, req.max_len, pos);
    if (!res.failure.empty()) res.body.clear();
    return res;
  }
};

inline UsageWorker &usage_worker() {
  static UsageWorker w;
  return w;
}

// The fetch scripts' call: a usage read, a whole 200 answer of at most `max_len` bytes or a failure.
inline void usage_fetch(const std::string &url, const std::string &key, size_t max_len, UsageDone done) {
  UsageRequest r;
  r.url = url;
  r.key = key;
  r.max_len = max_len;
  r.done = std::move(done);
  usage_worker().fetch(std::move(r));
}
// Any other request to the server (the settings read, telemetry, a settings save): `method` with
// the key and a JSON `body` (none when empty); `done` gets its status whatever it is, its body when
// it names a length within `max_len`, or a failure when no connection answered.
inline void usage_request(const char *method, const std::string &url, const std::string &key, const std::string &body,
                          size_t max_len, UsageDone done) {
  UsageRequest r;
  r.method = method;
  r.url = url;
  r.key = key;
  r.body = body;
  r.max_len = max_len;
  r.only_200 = false;
  r.done = std::move(done);
  usage_worker().fetch(std::move(r));
}
inline void usage_deliver() { usage_worker().deliver(); }
inline bool usage_idle() { return usage_worker().idle(); }

}  // namespace luxtokens_net
#endif
