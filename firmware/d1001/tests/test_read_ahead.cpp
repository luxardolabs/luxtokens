// Which read a standing page makes ahead, and when a page or a split shows what it has.
#include <cstdio>
#include <string>

#include "../common/d1001/read_ahead.h"

using namespace luxtokens_ui;

static int failures = 0;
static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}
static void expect_n(long long got, long long want, const char *what) {
  expect(std::to_string(got), std::to_string(want), what);
}

int main() {
  Rotation r;
  r.slots = rotation_slots("overview,sessions,trends,hosts,now", "", "");
  r.started = true;
  ReadTimes t;
  uint32_t now = 100000;
  auto stand = [&](const char *page) {
    for (r.index = 0; r.slots[r.index].page != page;) r.index++;
    r.shown_at = now;
    now += AHEAD_AFTER_MS;
  };
  auto next = [&](const std::string &split = "") {
    std::string s = ahead_source(r, t, now, split, 8000);
    if (!s.empty()) {
      t.ask(s, now);
      t.answer(s, now + 50);
    }
    now += 1000;
    return s;
  };

  // The page after, then the page before, then nothing until one is a cadence old.
  stand("sessions");
  r.shown_at = now;
  expect(ahead_source(r, t, now + AHEAD_AFTER_MS - 1, "", 0), "", "a page just swiped to reads nothing ahead");
  now += AHEAD_AFTER_MS;
  expect(next(), "trends", "the page after");
  expect(next(), "overview", "the page before");
  expect(next(), "", "both in: nothing");
  now += 27000;
  expect(next(), "", "29 s on: nothing yet");
  now += 1000;
  expect(next(), "overview", "the overview, 30 s old, again");
  expect(next(), "", "TRENDS' 60 s are not up");

  // From any of TRENDS' three screens the neighbours are the pages either side, not its own screens.
  t = ReadTimes();
  stand("trends");
  r.index++;
  expect(next(), "hosts", "WHEN: the page after TRENDS");
  expect(next(), "sessions", "... and the page before");
  // Round the ends, and a page made of two reads.
  t = ReadTimes();
  stand("overview");
  expect(next(), "sessions", "overview: the page after");
  expect(next(), "overview", "round to NOW, the last page: its first read");
  expect(next(), "", "... its second is SESSIONS', in already");

  // A server that does not answer is asked once a cadence, not every second.
  t = ReadTimes();
  stand("hosts");
  t.ask("overview", now);
  t.ask("sessions", now);
  t.ask("trends", now);
  now += 5000;
  expect(next(), "", "asked 5 s ago, no answer: waits");
  now += 10000;
  expect(next(), "overview", "NOW reads every 15 s: asked again");

  // TODAY BY's next split comes before the pages.
  r.slots = rotation_slots("breakdown,hosts", "", "");
  t = ReadTimes();
  stand("breakdown");
  breakdown_step_start(now);
  expect(breakdown_next(), "host", "the split after repo");
  expect(next(breakdown_next()), "breakdown:host", "the next split first");
  expect(next(breakdown_next()), "hosts", "then the page");
  breakdown_pick("model");
  expect(breakdown_next(), "", "a tapped split does not step: none ahead");

  // One page, or none: nothing to read.
  r.slots = rotation_slots("hosts", "", "");
  r.index = 0;
  t = ReadTimes();
  expect(next(), "", "one page has no neighbours");
  r.slots.clear();
  expect(next(), "", "no pages");

  // A read on its way is waited for, not asked again; one lost is.
  t = ReadTimes();
  t.ask("hosts", now);
  expect_n(t.waiting("hosts", now + 59999), 1, "asked, no answer yet");
  expect_n(t.waiting("hosts", now + 60000), 0, "a minute on: lost");
  t.ask("hosts", now);
  t.drop("hosts");
  expect_n(t.waiting("hosts", now), 0, "answered for another span: asked again");
  t.ask("hosts", now);
  t.fail("hosts");
  expect_n(t.waiting("hosts", now), 0, "failed: asked again");
  t.ask("hosts", now);
  t.answer("hosts", now);
  expect_n(t.waiting("hosts", now), 0, "answered");

  // What a page may show without a read, and when it reads next.
  t = ReadTimes();
  expect_n(fresh(t.page_age("hosts", now), 60000), 0, "never read: not fresh");
  t.answer("overview", now - 20000);
  expect_n(fresh(t.page_age("now", now), 15000), 0, "NOW with one of its two reads: not fresh");
  t.answer("sessions", now - 1000);
  expect_n(t.page_age("now", now), 20000, "a page is as old as its oldest read");
  expect_n(fresh(29999, 15000), 1, "just under two cadences: shown");
  expect_n(fresh(30000, 15000), 0, "two cadences old: read first");
  t.fail("sessions");
  expect_n(fresh(t.page_age("sessions", now), 15000), 0, "a failed read: read again when shown");
  expect_n(now - read_at_shown(now, 10000, 60000), 10000, "10 s old of 60: read in 50 s");
  expect_n(now - read_at_shown(now, 70000, 60000), 55000, "past its cadence: read 5 s after it shows");
  expect_n(now - read_at_shown(now, 4000, 5000), 0, "a 5 s cadence: a whole one from now");

  if (failures) return 1;
  std::printf("read_ahead: all passed\n");
  return 0;
}
