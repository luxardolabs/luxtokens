// TODAY BY's step, and any page coming up, on the display's own lines: drawn whole before its motion
// starts, read first only when its figures are not fresh, and no answer delivered under the motion.
#include <cstdint>
#include <cstdio>
#include <string>

#include "common/d1001/answers.h"
#include "common/d1001/motion_queue.h"
#include "common/d1001/page_frames.h"
#include "common/d1001/read_ahead.h"

using namespace luxtokens_ui;

static int failures = 0;
static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s:\n  got  '%s'\n  want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

static uint32_t clock_ms = 100000;
static uint32_t millis() { return clock_ms; }
static std::string did;
static void note(const std::string &s) { did += (did.empty() ? "" : ", ") + s; }

struct lv_event_t {};
struct lv_display_t {};
enum { LV_EVENT_REFR_START, LV_EVENT_REFR_READY };
static lv_display_t *lv_display_get_default() { return nullptr; }
static lv_display_t *lv_event_get_target(lv_event_t *) { return nullptr; }
template <typename F> static void lv_display_add_event_cb(lv_display_t *, F, int, void *) {}
static uint32_t lv_tick_get() { return clock_ms; }
// The first frame: 170 ms on the device.
static void lv_refr_now(void *) {
  note("drawn whole");
  clock_ms += 170;
}
#define ESP_LOGD(...) do {} while (0)

namespace luxtokens_ui {
static void frame_redraws(lv_display_t *, uint32_t) {}
static FrameWindow &flip_window() {
  static FrameWindow w;
  return w;
}
static void motion_settle() { motion_queue().settle(); }
static void motion_flush() {
  motion_queue().flush([](const Motion &) { note("motion starts"); });
}
}  // namespace luxtokens_ui
namespace luxtokens_net {
static int delivered = 0;
static void usage_deliver() { delivered++; }
}  // namespace luxtokens_net

#define id(x) x
static int active_screen = 17;
struct Log {
  void execute() {
#include "entry_log.inc"
  }
};
static Log entry_log;
static int donut = 0;
static void sweep(void *, int32_t) {}
static void paint() {
  note(entering() ? "painted, coming up" : "painted");
  clock_ms += 60;
  if (entering()) motion_queue().queue({&donut, sweep, 0, 4096, 600, 0});
}
struct Settle {
  void execute(bool have) {
    {
#include "settle_draw.inc"
    }
    auto reads = [&]() -> bool {
#include "settle_if.inc"
    };
    if (reads()) {
      note("read");
      clock_ms += 80;
      note("answered");
    }
    {
#include "settle_start.inc"
    }
  }
};
static Settle page_settle;
static void go(int step_ms) {
  did.clear();
  {
#include "go_before.inc"
  }
  paint();
  {
#include "go_after.inc"
  }
}
// The page's read (rotation_read.yaml): what it asks for.
static bool device_disabled = false;
static std::string asked;
struct Source {
  void execute(const std::string &source) {
    asked += source + " ";
    read_times().ask(source, millis());
  }
};
static Source source_fetch;
struct Paint {
  void execute() { note("painted"); }
};
static Paint paint_breakdown;
static std::string page_reads() {
  asked.clear();
  [&]() {
#include "read.inc"
  }();
  return asked;
}
static int deliveries() {
  int was = luxtokens_net::delivered;
  [&]() {
#include "deliver.inc"
  }();
  return luxtokens_net::delivered - was;
}

int main() {
  breakdown_step_start(clock_ms);
  breakdown_show("host");
  go(5000);
  expect(did, "painted, coming up, drawn whole, read, answered, motion starts", "a split never read");
  read_times().answer("breakdown:model", clock_ms);
  clock_ms += 4000;
  breakdown_show("model");
  go(5000);
  expect(did, "painted, coming up, drawn whole, motion starts", "a split read ahead: no read, one paint");
  expect(std::to_string(frame_window().screen) + " " + std::to_string(frame_window().from == clock_ms), "17 1",
         "its sweep's whole time is from its start, and its frames are counted");
  const PageFrame &sent = page_frames().pages.at(0);
  expect(std::to_string(sent.first_ms) + " " + std::to_string(sent.paint_ms) + " " + std::to_string(sent.paint_longest_ms),
         "170 60 60", "its first frame and its paint are kept for telemetry");

  expect(std::to_string(deliveries()), "0", "an answer waits while the sweep runs");
  clock_ms += 599;
  expect(std::to_string(deliveries()), "0", "... to its last frame");
  clock_ms += 1;
  expect(std::to_string(deliveries()), "1", "... and is delivered after it");
  // Its window logged and kept for telemetry, each figure in its own place.
  frame_window().start(17, clock_ms, 600);
  for (int wait : {10, 50}) {
    clock_ms += wait;
    frame_window().frame_start(clock_ms);
    clock_ms += 7;
    frame_window().frame_end(clock_ms);
  }
  clock_ms += 600;
  entry_log.execute();
  expect(page_frames().json(),
         "[{\"screen\":17,\"page\":null,\"first_ms\":170,\"paint_ms\":60,\"paint_longest_ms\":60,\"entry_ms\":600,"
         "\"frames\":2,\"longest_ms\":7,\"drawing_ms\":14,\"gap_ms\":57}]",
         "the sweep's window is kept for telemetry");
  go(5000);
  frame_window().left(clock_ms);
  expect(std::to_string(deliveries()), "1", "a page left mid-sweep holds nothing");
  flip_window().start(25, lv_tick_get(), 360);
  expect(std::to_string(deliveries()), "0", "a flip of the clock's digits holds it too");
  clock_ms += 360;
  expect(std::to_string(deliveries()), "1", "... until it ends");

  rotation().slots = rotation_slots("breakdown,now", "", "");
  read_times() = ReadTimes();
  breakdown_show("mcp");
  expect(page_reads(), "breakdown:mcp ", "TODAY BY reads the split it shows");
  expect(page_reads(), "", "... once, while that read is on its way");
  rotation().index = 1;
  read_times().ask("sessions", clock_ms);
  expect(page_reads(), "overview ", "NOW asks only for the read not on its way");
  // A disabled display reads nothing, and says of no split that it is being read.
  rotation().index = 0;
  breakdown_show("effort");
  device_disabled = true;
  expect(page_reads(), "", "disabled: no read");
  expect(std::to_string(breakdown_read().loading), "0", "... and none said to be coming");

  if (failures) return 1;
  std::printf("page_motion: all passed\n");
  return 0;
}
