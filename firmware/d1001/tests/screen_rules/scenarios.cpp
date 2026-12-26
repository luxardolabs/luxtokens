// What the page scripts show, run on their own lines: CLOCK's spend past midnight and with the reads
// failing, the night clock through a config read, HEADER's chart with an unknown bucket, and the
// brightness slider after a save that failed.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "common/d1001/answers.h"
#include "common/d1001/clock_view.h"
#include "common/d1001/rotation.h"
#include "common/d1001/settings_panel.h"

using namespace luxtokens_ui;

static int failures = 0;
static void expect(const std::string &got, const std::string &want, const std::string &what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what.c_str(), got.c_str(), want.c_str());
    failures++;
  }
}

#define id(x) x

// ── CLOCK
static std::string clock_page(long long epoch, const std::string &read_at, bool usage_stale) {
  double usage_today = 659.02, usage_month = 9000;
  int tz_off = -360;
  bool have_time = true;
  std::string ck_today, ck_month, ck_today_lbl = "TODAY", ck_month_lbl = "THIS MONTH";
  auto set = [](std::string &o, const std::string &s) { o = s; };
#include "clock.inc"
  return ck_today_lbl + " " + ck_today + " | " + ck_month_lbl + " " + ck_month;
}

// ── The rotation
struct Shown {
  std::vector<int> slots;
  void execute(int slot) { slots.push_back(slot); }
};
static std::string config_read(const char *pages, size_t index, int shown, bool night) {
  Rotation r;
  std::string pages_csv = pages, page_seconds_json, page_show_json;
  r.slots = rotation_slots(pages, "", "");
  r.index = index;
  r.night_clock = night;
  Shown rotation_show;
#include "start.inc"
  return "at " + std::to_string(r.index) + ", shown " + std::to_string(rotation_show.slots.size());
}

// ── HEADER's chart
static bool says_no_spend(const char *usd, const std::string &usage_read_at) {
  JsonDocument doc;
  deserializeJson(doc, std::string(R"({"data": {"spark": {"models": [{"model": "claude-opus-5-5", "usd": )") + usd + "}]}}}");
  OverviewRead r;
  parse_overview(doc.as<JsonObject>(), r);
  auto bands = spark_bands(r.spark_models, r.spark_usd, (size_t)r.spark_buckets);
  int spark_none = 0;
  bool hidden = false;
  auto lv_obj_set_hidden = [&](int, bool h) { hidden = h; };
#include "spark.inc"
  return !hidden;
}

// ── The slider
struct Time {
  long long timestamp = 1796800000;
  bool is_valid() const { return true; }
};
struct Clock {
  Time now() const { return Time(); }
};
struct Light {
  void execute(int, bool) {}
};
struct Save {
  int sent = 0;
  void execute(const std::string &) { sent++; }
};
static Save settings_save;
static void let_go(int at) {
  Clock ntp;
  Light settings_light;
  int settings_level_slider = at, settings_level_caption = 0, settings_schedule_lbl = 0;
  auto lv_slider_get_value = [](int v) { return v; };
  auto lv_label_set_text = [](int, const char *) {};
#include "slider.inc"
}

// ── The config's zone
static long long clock_now = 0;
struct Now {
  long long timestamp;
  bool is_valid() const { return true; }
};
struct Ntp {
  Now now() const { return {clock_now}; }
};
namespace luxwx_nvs {
static void write_u32(const char *, uint32_t) {}
}  // namespace luxwx_nvs
static void config_zone(const char *zone, int offset, long long at) {
  clock_now = at;
  Ntp ntp;
  JsonDocument root;
  root["timezone_offset_minutes"] = offset;
  auto safe_str = [&](const char *) { return std::string(zone); };
#include "zone.inc"
}

// ── The night clock's reads
struct Fetch {
  int asked = 0;
  void execute() { asked++; }
};
static int night_reads(uint32_t since_ms) {
  Rotation r;
  r.read_at = 1000;
  uint32_t now_ms = 1000 + since_ms;
  Fetch fetch_overview;
#include "night.inc"
  return fetch_overview.asked;
}

// ── WHEN: its first card's note, and what its grid's place says when it draws no hour
static std::string when_note(const char *hour_week, const char *note = "") {
  JsonDocument doc;
  deserializeJson(doc, std::string(R"({"data": {"hour_week": )") + hour_week + R"(, "hour_week_note": ")" + note + "\"}}");
  TrendsRead t;
  parse_trends(doc.as<JsonObject>(), t);
  t.read_once = true;
#include "when.inc"
  std::vector<double> hours;
  for (auto &day : t.hour_week) hours.insert(hours.end(), day, day + 24);
  const bool hours_empty = !t.hours_known || heat_levels(hours).empty();
#include "when_none.inc"
  return insights[0].note + " | " + hours_none;
}

static std::string when_before_read() {
  TrendsRead t;
#include "when.inc"
  const bool hours_empty = true;
#include "when_none.inc"
  return insights[0].note + " | " + hours_none;
}

int main() {
  const long long evening = utc_epoch(2026, 12, 9, 5, 58, 0);  // 11:58 PM on the 8th in Chicago
  expect(clock_page(evening, "2026-12-09T05:57:00Z", false), "TODAY $659.02 | THIS MONTH $9,000.00", "CLOCK, just read");
  expect(clock_page(evening + 180, "2026-12-09T05:57:00Z", false), "TODAY – | THIS MONTH $9,000.00",
         "CLOCK past midnight, before the next read: yesterday's spend is not today's");
  expect(clock_page(evening + 7 * 3600, "2026-12-09T05:57:00Z", true), "TODAY, STALE – | THIS MONTH, STALE $9,000.00",
         "CLOCK at 7 AM, the reads failing since");
  expect(clock_page(utc_epoch(2027, 1, 1, 6, 1, 0), "2027-01-01T05:59:00Z", false), "TODAY – | THIS MONTH –",
         "CLOCK into a new month");
  expect(clock_page(evening, "", false), "TODAY $659.02 | THIS MONTH $9,000.00", "CLOCK, a read that names no time");

  expect(config_read("overview,sessions,requests,hosts", 3, 25, true), "at 3, shown 0", "the night clock through a config read");
  expect(config_read("overview,clock,hosts", 2, 25, true), "at 2, shown 0", "... in the playlist too");
  expect(config_read("overview,sessions", 1, 13, false), "at 1, shown 0", "by day the page shown stays");
  expect(config_read("overview,sessions", 1, 18, false), "at 1, shown 1", "a page not listed: another shows");

  expect(std::to_string(says_no_spend("[5, 0, 7]", "x")), "0", "HEADER: spend, not 'no spend'");
  expect(std::to_string(says_no_spend("[5, null, 7]", "x")), "0", "HEADER: an unknown bucket is not 'no spend'");
  expect(std::to_string(says_no_spend("[0, 0, 0]", "x")), "1", "HEADER: six hours of nothing say so");
  expect(std::to_string(says_no_spend("[]", "")), "0", "HEADER: nothing read yet says nothing");

  const long long change = utc_epoch(2026, 11, 1, 7, 0, 0);
  config_zone("America/Chicago", -300, change - 100);
  config_zone("America/Chicago", -360, change + 200);
  expect(local_hhmm("2026-11-01T06:50:00Z", -360), "1:50 AM", "a time before the clocks went back, after a config read");

  expect(std::to_string(night_reads(60000)) + std::to_string(night_reads(NIGHT_READ_MS)), "01", "the night clock's reads");
  expect(std::to_string(night_reads(26u * 86400000u)), "1", "... after 26 days without one");

  expect(when_note("null", "The hours cannot show this filter."), "no hours to show | The hours cannot show this filter.",
         "WHEN: no hours in the answer: the server's reason");
  expect(when_note("null"), "no hours to show | The hours could not be read.", "WHEN: ... from a server that gives none");
  expect(when_note("{\"values\": [[0],[0],[0],[0],[0],[0],[0]]}"), "no spend in the range | Nothing in this range.",
         "WHEN: every hour zero");
  expect(when_note("{\"values\": [[0,null],[0],[0],[0],[0],[0],[0]]}"), "no hours to show | The hours could not be read.",
         "WHEN: an hour unknown and none spent");
  expect(when_note("{\"values\": [[0,4],[0],[0],[0],[0],[0],[0]]}"), "$4.00 in that hour | ", "WHEN: an hour spent");
  expect(when_before_read(), " | ", "WHEN before the first read claims nothing");

  JsonDocument config;
  deserializeJson(config, R"({"brightness": {"day": 60, "night": 60, "night_start_hour": 22, "night_end_hour": 7}})");
  parse_display_settings(config.as<JsonObjectConst>(), display_settings());
  let_go(60);
  expect(std::to_string(settings_save.sent), "0", "the slider let go where it was: nothing to save");
  let_go(40);
  let_go(40);
  expect(std::to_string(settings_save.sent), "2", "the level set again before the server is known to hold it: sent again");
  config["brightness"]["day"] = config["brightness"]["night"] = 40;
  parse_display_settings(config.as<JsonObjectConst>(), display_settings());
  let_go(40);
  expect(std::to_string(settings_save.sent), "2", "once the server holds it: nothing to save");

  if (failures) return 1;
  std::printf("screen_rules: all passed\n");
  return 0;
}
