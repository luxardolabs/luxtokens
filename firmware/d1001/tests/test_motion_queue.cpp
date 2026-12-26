// motion_queue.h: a page's entry animations wait, held at their start, until the page is painted and
// its read is in (rotation_show), so the work that holds the loop meanwhile does not use up their
// time. A paint during the wait moves a waiting animation's end, never jumps it there. Run with
// `make unit`.
#include <cstdint>
#include <cstdio>
#include <map>

#include "../common/d1001/motion_queue.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(bool ok, const char *what) {
  if (!ok) {
    std::printf("FAIL %s\n", what);
    failures++;
  }
}

static std::map<void *, int32_t> width, opa;
static void set_width(void *o, int32_t v) { width[o] = v; }
static void set_opa(void *o, int32_t v) { opa[o] = v; }

static void frame_window_cases() {
  FrameWindow w;
  w.start(19, 1000, 0);
  w.frame_start(1000);
  w.frame_end(1100);
  expect(!w.open && w.frames == 0, "no animations: the window stays shut");

  w.start(19, 1000, 1000);
  w.frame_start(1000);
  w.frame_end(1180);
  w.frame_start(1200);
  w.frame_end(1260);
  w.frame_end(1300);  // an end without a start counts nothing
  expect(w.frames == 2, "two frames");
  expect(w.longest == 180, "the longest frame");
  expect(w.busy == 240, "the time spent drawing");
  expect(!w.due(1999) && w.due(2000), "due at the end of the span");
  expect(w.fps() == 2, "2 frames over 1 s is 2 fps");

  // The longest time from one frame drawn to the next, the wait and the drawing both in it.
  expect(w.gap == 80, "1180 to 1260 is the longest gap");
  w.start(19, 5000, 1000);
  expect(w.gap == 0, "a new window has no gap");
  w.frame_start(5300);
  w.frame_end(5310);
  expect(w.gap == 0, "one frame has no gap: the wait before it is not between two frames");
  w.frame_start(5320);
  w.frame_end(5330);
  w.frame_start(5450);
  w.frame_end(5460);
  w.frame_start(5470);
  w.frame_end(5480);
  expect(w.gap == 130, "the longest kept, 5330 to 5460");
  w.left(5500);
  w.frame_start(5900);
  w.frame_end(5910);
  expect(w.gap == 130, "the next page's first frame is no gap of this one's");
  w.start(12, 0xFFFFFF00u, 1000);
  w.frame_start(0xFFFFFFE0u);
  w.frame_end(0xFFFFFFF0u);
  w.frame_start(0x10u);
  w.frame_end(0x20u);
  expect(w.gap == 48, "a gap across the wrap");
  // An answer held until the motion ends is painted then, before the window is logged: that wait is
  // no gap of the motion's, and a stall over the window's end counts up to it.
  w.start(19, 1000, 600);
  w.frame_start(1560);
  w.frame_end(1570);
  w.frame_start(1580);
  w.frame_end(1590);
  w.frame_start(1790);
  w.frame_end(1800);
  expect(w.gap == 20, "the wait after the window's end is no gap in its motion");
  w.frame_start(1890);
  w.frame_end(1900);
  expect(w.gap == 20, "... nor is any after it");
  w.start(19, 1000, 600);
  w.frame_start(1100);
  w.frame_end(1110);
  w.frame_start(1790);
  w.frame_end(1800);
  expect(w.gap == 490, "a stall over the window's end counts up to its end");

  w.start(12, 0xFFFFFF00u, 1000);  // across millis() wrapping
  expect(!w.due(0x100u) && w.due(0x2F0u), "due across the wrap");

  // What the frames redraw: summed, averaged over the frames, and the largest frame's box.
  w.start(20, 0, 1000);
  // As LV_EVENT_REFR_START runs them: the frame's start, then what it redraws.
  w.frame_start(0);
  w.redraws(0, 400, 10, 20, 20, 20);
  w.frame_end(10);
  w.frame_start(20);
  w.redraws(20, 1200, 0, 0, 60, 20);
  w.frame_end(30);
  expect(w.px_per_frame() == 800, "800 px a frame on average");
  expect(w.most_at == 20, "the largest redraw came 20 ms into the window");
  expect(w.most_px == 1200 && w.most_w == 60 && w.most_h == 20 && w.most_x == 0 && w.most_y == 0,
         "the frame that redrew the most, with its box");
  w.start(20, 0, 1000);
  expect(w.redrawn_px == 0 && w.most_px == 0 && w.px_per_frame() == 0, "a new window starts with nothing redrawn");
  w.open = false;
  w.redraws(0, 500, 0, 0, 10, 50);
  expect(w.redrawn_px == 0, "nothing counts while the window is shut");

  // The page left before its window ran out: the window ends there, due now, over the time the
  // page was on screen, and the next page's frames are not its own.
  w.start(21, 1000, 600);
  w.frame_start(1000);
  w.frame_end(1010);
  w.redraws(1020, 4000, 0, 0, 100, 40);
  w.frame_start(1020);
  w.frame_end(1030);
  w.left(1200);
  expect(w.due(1200) && w.cut, "a page left: its window is due at once, marked cut short");
  expect(w.span == 200 && w.frames == 2 && w.fps() == 10, "its fps over the 200 ms it was shown");
  w.frame_start(1210);
  w.redraws(1210, 1024000, 0, 0, 1280, 800);
  w.frame_end(1350);
  expect(w.frames == 2 && w.longest == 10 && w.most_px == 4000, "the next page's first frame is not counted");
  w.left(1400);
  expect(w.span == 200, "leaving again changes nothing");
  w.open = false;
  w.left(1500);
  expect(!w.open && !w.due(1500), "a shut window stays shut when its page is left");
  w.start(22, 2000, 600);
  expect(!w.cut && !w.due(2000), "a new window is not cut");
}

static void rain_cases() {
  // Highest first: the 9 starts at 0, then 5, then 1, spread over the three valued cells as
  // luxwx's calendar spreads its days with data; NaN after them all; batched to 50 ms.
  std::vector<uint32_t> d = rain_delays({1.0, 9.0, std::nan(""), 5.0});
  expect(d[1] == 0, "the highest value starts first");
  expect(d[3] == 300, "the second of three valued cells starts 1/3 of 1000 ms in, batched to 50 ms");
  expect(d[0] == 650, "the third starts 2/3 in");
  expect(d[2] == RAIN_MS, "a cell with no value starts after every valued one");
  // A calendar mostly before its data (dev's: 19 days of data in 371 cells): the valued days still
  // spread over the whole second, not crowded into its first sliver.
  std::vector<double> sparse(371, std::nan(""));
  for (size_t i = 352; i < 371; i++) sparse[i] = (double)(i - 351);
  std::vector<uint32_t> s = rain_delays(sparse);
  uint32_t last_valued = 0;
  for (size_t i = 352; i < 371; i++) last_valued = s[i] > last_valued ? s[i] : last_valued;
  expect(last_valued >= 800, "a few valued days among many empty ones still rain over the second");
  std::vector<uint32_t> low = rain_delays({1.0, 9.0, 5.0}, false);
  expect(low[0] == 0 && low[2] < low[1], "lowest first");
  std::vector<uint32_t> ties = rain_delays({2.0, 2.0, 2.0});
  expect(ties[0] <= ties[1] && ties[1] <= ties[2], "ties keep the cells' own order");
  std::vector<double> many(168);
  for (size_t i = 0; i < many.size(); i++) many[i] = (double)(i % 17);
  std::vector<uint32_t> m = rain_delays(many);
  uint32_t last = 0;
  for (uint32_t v : m) {
    expect(v % RAIN_BATCH_MS == 0, "every delay is a batch boundary");
    last = v > last ? v : last;
  }
  expect(last < RAIN_MS, "every cell starts within the second");
  expect(rain_delays({}).empty(), "no cells, no delays");
}

// A paint that draws TRENDS, WHEN and DAYS animates only the section of the page coming up.
static void entry_scope_cases() {
  entering() = true;
  {
    EntryScope entry;
    entry.only(false);
    expect(!entering(), "a section of a page not shown queues nothing");
    entry.only(true);
    expect(entering(), "the section of the page coming up animates");
    entry.only(false);
    expect(!entering(), "and the next page's section does not");
  }
  expect(entering(), "entering is put back when the paint ends");
  entering() = false;
  {
    EntryScope entry;
    entry.only(true);
    expect(!entering(), "a repaint outside entry animates nothing, shown or not");
  }
  expect(!entering(), "and stays out of entry");
}

int main() {
  frame_window_cases();
  rain_cases();
  entry_scope_cases();
  {
    MotionQueue q;
    int a = 0, b = 0;
    auto set = [](void *o, int32_t v) { *(int *)o = (int)v; };
    q.queue({&a, set, 0, 10, 600, 0});
    q.queue({&b, set, 0, 10, 350, 900});
    expect(q.span() == 1250, "the span is the latest end, delay included");
  }
  int bar = 0, card = 0;
  MotionQueue q;
  q.queue({&bar, set_width, 0, 300, 600, 0});
  expect(width[&bar] == 0, "a queued animation is held at its start");
  q.queue({&card, set_opa, 0, 255, 450, 50});
  expect(q.waiting(&bar, set_width) && q.waiting(&card, set_opa), "both wait");
  expect(!q.waiting(&bar, set_opa), "waiting is per object and property");

  // The read's paint, outside entry: the bar's end moves to the new figure, it stays at its start.
  expect(q.retarget(&bar, set_width, 420), "a waiting animation takes the new end");
  expect(width[&bar] == 0, "and stays held at its start");
  int other = 0;
  expect(!q.retarget(&other, set_width, 10), "nothing waits for another object");
  // The read's paint drew the object at its end meanwhile (a chart's picture taken again shows all
  // of it): the retarget puts it back at its start, so the page's first frame shows it there and
  // the animation runs once.
  width[&bar] = 420;
  expect(q.retarget(&bar, set_width, 430), "a waiting animation takes the newer end");
  expect(width[&bar] == 0, "and puts the object back at its start");

  // A second entry paint of the same object replaces its animation, not adds one.
  q.queue({&bar, set_width, 0, 500, 600, 22});
  std::vector<Motion> started;
  q.flush([&](const Motion &m) { started.push_back(m); });
  expect(started.size() == 2, "the flush starts each waiting animation once");
  expect(started[0].to == 500 && started[0].delay == 22, "with its latest end and delay");
  expect(!q.waiting(&bar, set_width) && !q.waiting(&card, set_opa), "nothing waits after the flush");

  // A page left before its flush: what waited is put at its end.
  q.queue({&card, set_opa, 0, 255, 450, 0});
  q.retarget(&card, set_opa, 200);
  q.settle();
  expect(opa[&card] == 200 && !q.waiting(&card, set_opa), "settle puts each waiting one at its end");

  if (failures) {
    std::printf("test_motion_queue: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("motion_queue: all passed\n");
  return 0;
}
