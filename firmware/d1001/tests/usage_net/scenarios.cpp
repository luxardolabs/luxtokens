// What a slow, stalled, trickling or reset connection does to the usage reads: every one ends, says so,
// and lets the read behind it go on. The client's timeout and the worker's deadline are shortened.
#define USE_ESP32
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <functional>
#include <string>
#include <thread>
#include <vector>

#include "common/d1001/usage_worker.h"

using namespace luxtokens_net;

static int failures = 0;
static void expect(bool ok, const std::string &what) {
  if (!ok) {
    std::printf("FAIL %s\n", what.c_str());
    failures++;
  }
}

static void nap(int ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }
static void say(int c, const std::string &s) { send(c, s.data(), s.size(), MSG_NOSIGNAL); }

// The path of one request, or "" when the peer closed.
static std::string request_in(int c) {
  std::string r;
  char b[4096];
  while (r.find("\r\n\r\n") == std::string::npos) {
    int n = recv(c, b, sizeof b, 0);
    if (n <= 0) return "";
    r.append(b, n);
  }
  size_t a = r.find(' ') + 1;
  return r.substr(a, r.find(' ', a) - a);
}

static const std::string OK2 = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}";

static int serve(std::function<void(int)> each) {
  int s = socket(AF_INET, SOCK_STREAM, 0);
  sockaddr_in a = {};
  a.sin_family = AF_INET;
  a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  bind(s, (sockaddr *)&a, sizeof a);
  listen(s, 8);
  socklen_t n = sizeof a;
  getsockname(s, (sockaddr *)&a, &n);
  std::thread([s, each] {
    for (;;) {
      int c = accept(s, nullptr, nullptr);
      std::thread([c, each] { each(c); close(c); }).detach();
    }
  }).detach();
  return ntohs(a.sin_port);
}

static int64_t ms() { return esp_timer_get_time() / 1000; }

// A second read on a connection the server ended in `how` after the first, and the time it took.
static bool second_read(const std::string &how, int64_t *took, std::string *over) {
  static std::atomic<int> connections;
  connections = 0;
  int port = serve([how](int c) {
    int mine = ++connections;
    while (!request_in(c).empty()) {
      say(c, OK2);
      if (mine > 1) continue;
      if (how == "stalls") {
        request_in(c);
        nap(5000);
      } else if (how == "resets") {
        nap(50);
        linger l = {1, 0};
        setsockopt(c, SOL_SOCKET, SO_LINGER, &l, sizeof l);
      } else {
        nap(50);
      }
      return;
    }
  });
  UsageClient client;
  client.timeout_ms = 1500;
  std::string url = "http://127.0.0.1:" + std::to_string(port) + "/a";
  uint8_t b[8];
  auto one = client.request("GET", url, "k", "");
  expect(std::string(client.connection) == "new connection", "the first read is over a new connection");
  one->read(b, 2);
  one->end();
  nap(200);
  int64_t t = ms();
  auto two = client.request("GET", url, "k", "");
  *took = ms() - t;
  *over = client.connection;
  return two != nullptr && two->status_code == 200;
}

int main() {
  int64_t took = 0;
  std::string over;
  expect(second_read("closes", &took, &over), "a held connection the server closed is reopened");
  expect(over == "held, then new connection", "... and says both: " + over);
  expect(second_read("resets", &took, &over), "a held connection the server reset is reopened");
  expect(!second_read("stalls", &took, &over), "a held connection that stalls fails");
  expect(over == "held connection", "... and says it was held: " + over);
  expect(took < 2500, "... after one timeout, not two (" + std::to_string(took) + " ms)");

  int port = serve([](int c) {
    for (std::string path; !(path = request_in(c)).empty();) {
      if (path == "/fast") {
        say(c, OK2);
      } else if (path == "/drip") {
        say(c, "HTTP/1.1 200 OK\r\nContent-Length: 300\r\n\r\n");
        for (int i = 0; i < 300; i++) say(c, " "), nap(100);
      } else if (path == "/headers") {
        say(c, "HTTP/1.1 200 OK\r\nX-Slow: ");
        for (int i = 0; i < 300; i++) say(c, "a"), nap(100);
      } else if (path == "/slow") {
        say(c, "HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n");
        for (int i = 0; i < 10; i++) say(c, " "), nap(150);
      } else {
        say(c, "HTTP/1.1 200 OK\r\nContent-Length: 300\r\n\r\n0123456789");
        nap(20000);
        return;
      }
    }
  });
  usage_client().timeout_ms = 1000;
  usage_worker().deadline_ms = 3000;
  std::string base = "http://127.0.0.1:" + std::to_string(port);
  auto run = [&](const std::string &path, bool answered) {
    std::string why = "nothing said";
    bool behind = false;
    int64_t t = ms(), at = -1;
    usage_fetch(base + path, "k", 4096, [&](const UsageResult &r) { why = r.ok() ? "" : r.failure, at = ms() - t; });
    usage_fetch(base + "/fast", "k", 4096, [&](const UsageResult &r) { behind = r.ok(); });
    while (ms() - t < 6000 && !behind) usage_deliver(), nap(10);
    expect(at >= 0 && at < 4000 && why.empty() == answered, path + ": " + why + " after " + std::to_string(at) + " ms");
    expect(behind, path + ": the read behind it is answered");
  };
  run("/slow", true);  // 1.5 s, each wait short: an honest slow answer is left alone
  run("/stall", false);
  run("/drip", false);
  run("/headers", false);
  run("/slow", true);

  // A failed read says how long it took and over what connection, whether no connection answered, the
  // answer stopped part way or nothing listens at all.
  {
    auto failed = [&](const std::string &url) {
      UsageResult got;
      bool done = false;
      usage_fetch(url, "k", 4096, [&](const UsageResult &r) { got = r, done = true; });
      for (int64_t t = ms(); !done && ms() - t < 6000;) usage_deliver(), nap(2);
      return got;
    };
    UsageResult held = failed(base + "/stall");
    expect(held.failure == "short answer" && std::string(held.connection) == "held connection" && held.took_ms >= 950 && held.took_ms < 3000,
           "a stalled answer: " + read_failure("month", held.failure, held));
    int gone = serve([](int) {});  // takes the connection and closes it unanswered
    UsageResult fresh = failed("http://127.0.0.1:" + std::to_string(gone) + "/a");
    expect(fresh.failure == "connection error" && std::string(fresh.connection) == "new connection" && fresh.took_ms < 900,
           "a connection closed unanswered: " + read_failure("month", fresh.failure, fresh));
  }

  // A server that is down behind its proxy: each 502 brings its page with its headers. A usage read
  // refuses it unread, a settings read takes it; neither reaches the answers after it, and the first
  // good answer is read whole.
  {
    static const std::string PAGE = "<html><h1>502 Bad Gateway</h1></html>";
    std::atomic<bool> down{true};
    int proxy = serve([&down](int c) {
      while (!request_in(c).empty()) {
        if (!down) say(c, OK2);
        else say(c, "HTTP/1.1 502 Bad Gateway\r\nContent-Length: " + std::to_string(PAGE.size()) + "\r\n\r\n" + PAGE);
      }
    });
    const std::string at = "http://127.0.0.1:" + std::to_string(proxy);
    auto ask = [&](bool settings) {
      UsageResult got;
      bool done = false;
      auto take = [&](const UsageResult &r) { got = r, done = true; };
      if (settings) usage_request("GET", at + "/config", "k", "", 8192, take);
      else usage_fetch(at + "/usage", "k", 4096, take);
      for (int64_t t = ms(); !done && ms() - t < 4000;) usage_deliver(), nap(2);
      return got;
    };
    for (int cycle = 0; cycle < 3; cycle++) {
      for (int i = 0; i < 4; i++) expect(ask(false).failure == "HTTP 502", "down: a usage read says HTTP 502");
      UsageResult config = ask(true);
      expect(config.status == 502 && config.body == PAGE, "down: a settings read gets its own answer");
    }
    ask(false);
    down = false;
    UsageResult up = ask(false);
    expect(up.ok() && up.body == "{}", "up again: the first answer is read whole, got \"" + up.body + "\" " + up.failure);
  }

  // The deadline landing just as answers end: a socket number given back, and taken by another
  // connection of the display's, is never the one shut down.
  std::atomic<int> broken{0};
  std::atomic<bool> stop{false};
  int echo = serve([](int c) {
    char b[8];
    for (int n; (n = recv(c, b, sizeof b, 0)) > 0;) send(c, b, n, MSG_NOSIGNAL);
  });
  int timed = serve([](int c) {
    for (std::string path; !(path = request_in(c)).empty();) nap(atoi(path.c_str() + 1)), say(c, OK2);
  });
  std::vector<std::thread> others;
  for (int k = 0; k < 4; k++) {
    others.emplace_back([&] {
      while (!stop) {
        int s = socket(AF_INET, SOCK_STREAM, 0);
        sockaddr_in a = {};
        a.sin_family = AF_INET;
        a.sin_port = htons(echo);
        a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        connect(s, (sockaddr *)&a, sizeof a);
        for (int i = 0; i < 3; i++) {
          char b = 'x';
          if (send(s, &b, 1, MSG_NOSIGNAL) != 1 || recv(s, &b, 1, 0) != 1) broken++;
          std::this_thread::sleep_for(std::chrono::microseconds(200));
        }
        close(s);
      }
    });
  }
  usage_worker().deadline_ms = 20;
  int unanswered = 0;
  for (int64_t t = ms(), n = 0; ms() - t < 8000; n++) {
    bool done = false;
    // The read behind has the same deadline, which a busy machine can pass honestly. The first takes
    // `first` ms or is cut at the deadline, so one unanswered sooner than that and a deadline more
    // after both were asked for was cut before its own time.
    const int64_t asked = ms(), first = 18 + n % 6, deadline = usage_worker().deadline_ms;
    usage_fetch("http://127.0.0.1:" + std::to_string(timed) + "/" + std::to_string(first), "k", 64, [](const UsageResult &) {});
    usage_fetch("http://127.0.0.1:" + std::to_string(timed) + "/0", "k", 64, [&, asked, first, deadline](const UsageResult &r) {
      done = true, unanswered += !r.ok() && ms() - asked < std::min(first, deadline) + deadline;
    });
    while (!done) usage_deliver(), std::this_thread::sleep_for(std::chrono::microseconds(100));
  }
  stop = true;
  for (auto &o : others) o.join();
  expect(broken == 0, "another connection's socket is never shut (" + std::to_string(broken) + " were)");
  expect(unanswered == 0, "the read behind one that was cut is answered (" + std::to_string(unanswered) + " were not)");

  if (failures == 0) std::printf("usage_net: all passed\n");
  std::fflush(stdout);
  _exit(failures ? 1 : 0);
}
