// settings_panel.h: the gear panel's reading of GET /config (brightness, theme, theme_packs), on the
// shapes docs/API.md pins and past them, its schedule line, and the bodies it saves with (PATCH
// /api/v1/devices/{id}/settings). Run with `make unit`.
#include <cstdio>
#include <string>

#include "../common/d1001/settings_panel.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(bool ok, const char *what) {
  if (!ok) {
    std::printf("FAIL %s\n", what);
    failures++;
  }
}

static void expect_eq(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

static bool parse(const std::string &json, DisplaySettings &out) {
  JsonDocument doc;
  if (deserializeJson(doc, json)) return false;
  return parse_display_settings(doc["data"].as<JsonObjectConst>(), out);
}

int main() {
  // The config answer as docs/API.md pins it.
  DisplaySettings s;
  expect(parse(R"({"data": {"brightness": {"day": 60, "night": 20, "night_start_hour": 22, "night_end_hour": 7},
                   "theme": {"pack": "fjord", "scheme": "light"},
                   "theme_packs": ["ember", "fjord", "mono"]}})",
               s),
         "a config answer parses");
  expect(s.day == 60 && s.night == 20 && s.night_start == 22 && s.night_end == 7, "the brightness schedule");
  expect_eq(s.pack, "fjord", "the pack");
  expect_eq(s.scheme, "light", "the scheme");
  expect(s.packs.size() == 3 && s.packs[1] == "fjord", "the packs, in the server's order");
  expect_eq(pack_options(s.packs), "Ember\nFjord\nMono", "the dropdown's options");
  expect(pack_index(s.packs, "fjord") == 1, "the display's pack is chosen");
  expect(pack_index(s.packs, "gone") == 0, "a pack not listed picks the first");

  // An older server sends no theme_packs: the display's own pack is the one choice.
  expect(parse(R"({"data": {"theme": {"pack": "ember", "scheme": "dark"}}})", s), "a config without packs parses");
  expect(s.packs.size() == 1 && s.packs[0] == "ember", "without theme_packs, the display's own pack");
  expect(s.day == 0 && s.night == 0, "without brightness, no schedule");

  // The display's pack left out of the list stays pickable, first.
  expect(parse(R"({"data": {"theme": {"pack": "velvet", "scheme": "dark"}, "theme_packs": ["ember"]}})", s),
         "a list without the display's pack parses");
  expect(s.packs.size() == 2 && s.packs[0] == "velvet", "the display's pack is put first");

  // Past the shapes: wrong types, out-of-range values, a pack with a line break, too many packs.
  expect(parse(R"({"data": {"brightness": {"day": "60", "night": 400, "night_start_hour": -1, "night_end_hour": 24},
                   "theme": {"pack": 7, "scheme": null},
                   "theme_packs": ["ember", 3, null, "", "a\nb", "mono"]}})",
               s),
         "a hostile config parses");
  expect(s.day == 0 && s.night == 100, "a level that is text is 0; one past 100 is 100");
  expect(s.night_start == 0 && s.night_end == 0, "an hour outside 0-23 is 0");
  expect(s.pack.empty() && s.scheme.empty(), "a pack or scheme that is not text is empty");
  expect(s.packs.size() == 2 && s.packs[0] == "ember" && s.packs[1] == "mono",
         "packs that are not text, empty or hold a line break are skipped");
  std::string many = R"({"data": {"theme_packs": [)";
  for (int i = 0; i < 100; i++) many += std::string(i ? "," : "") + "\"p" + std::to_string(i) + "\"";
  many += "]}}";
  expect(parse(many, s) && s.packs.size() == PACKS_MAX, "the packs are held to PACKS_MAX");
  expect(!parse(R"({"data": null})", s), "no data is refused");

  // The night hours, across midnight and not.
  expect(night_at(23, 22, 7) && night_at(3, 22, 7) && !night_at(7, 22, 7) && !night_at(12, 22, 7),
         "night from 22 to 7 crosses midnight");
  expect(night_at(1, 0, 6) && !night_at(6, 0, 6), "night from 0 to 6");
  expect(!night_at(5, 5, 5), "the same hours mean no night");

  // The schedule line, in either clock.
  DisplaySettings line;
  line.day = 60;
  line.night = 20;
  line.night_start = 22;
  line.night_end = 7;
  set_time_format("12h");
  expect_eq(schedule_text(line), "Day 60% \xC2\xB7 night 20% from 10p to 7a", "the schedule, 12h");
  set_time_format("24h");
  expect_eq(schedule_text(line), "Day 60% \xC2\xB7 night 20% from 22 to 07", "the schedule, 24h");
  set_time_format("12h");
  line.night_start = line.night_end = 0;
  expect_eq(schedule_text(line), "60% all day", "no night hours");
  line.day = 0;
  expect_eq(schedule_text(line), "Off all day", "a day level of 0 is off");
  line.day = 60;
  line.night_start = 22;
  line.night_end = 7;
  line.night = 0;
  expect_eq(schedule_text(line), "Day 60% \xC2\xB7 night off from 10p to 7a", "a night level of 0 is off");
  line.night = 20;
  line.night_mode = NightMode::Off;
  expect_eq(schedule_text(line), "Day 60% \xC2\xB7 night off from 10p to 7a", "night_mode off");
  line.night_mode = NightMode::Clock;
  expect_eq(schedule_text(line), "Day 60% \xC2\xB7 night the clock at 20% from 10p to 7a", "night_mode clock");
  line.night_mode = NightMode::RedClock;
  expect_eq(schedule_text(line), "Day 60% \xC2\xB7 night the red clock at 20% from 10p to 7a", "night_mode red_clock");

  // The slider goes to 0 (off); while it is dragged the backlight stays readable.
  expect(preview_level(0) == PREVIEW_MIN && preview_level(3) == PREVIEW_MIN && preview_level(40) == 40,
         "the preview is never dark");
  expect_eq(level_text(0), "off", "0 reads off");
  expect_eq(level_text(35), "35%", "a level reads as a percent");

  // night_mode from the config: absent or unknown is dim.
  expect(parse(R"({"data": {"night_mode": "red_clock"}})", s) && s.night_mode == NightMode::RedClock, "night_mode red_clock");
  expect(parse(R"({"data": {"night_mode": 3}})", s) && s.night_mode == NightMode::Dim, "a night_mode that is not text is dim");
  expect(parse(R"({"data": {}})", s) && s.night_mode == NightMode::Dim, "no night_mode is dim");

  // The bodies the panel saves with: only what it changed.
  expect_eq(brightness_body(false, 60), R"({"brightness":{"day":60}})", "a day level");
  expect_eq(brightness_body(true, 0), R"({"brightness":{"night":0}})", "a night level of 0 (off)");
  expect_eq(brightness_body(true, -3), R"({"brightness":{"night":0}})", "a level is held to 0");
  expect_eq(brightness_body(false, 250), R"({"brightness":{"day":100}})", "a level is held to 100");
  expect_eq(theme_body("fjord", "light"), R"({"theme":{"pack":"fjord","scheme":"light"}})", "a theme");
  expect_eq(theme_body("fjord", "anything"), R"({"theme":{"pack":"fjord","scheme":"dark"}})",
            "a scheme that is not light is dark");
  expect_eq(theme_body("a\"b", "dark"), R"({"theme":{"pack":"a\"b","scheme":"dark"}})", "a pack is escaped");

  // The hours a level goes to are the hours it is let go in: a panel opened at 21:59 and let go at
  // 22:01 sets the night's level (night from 22, zone UTC).
  DisplaySettings hours;
  hours.night_start = 22;
  hours.night_end = 7;
  const long long at_2159 = 1796767140LL;  // 2026-12-08 21:59 UTC
  expect(!night_now(true, at_2159, hours), "21:59 is day");
  expect(night_now(true, at_2159 + 120, hours), "22:01 is night");
  expect_eq(brightness_body(night_now(true, at_2159 + 120, hours), 45), R"({"brightness":{"night":45}})",
            "a level let go at 22:01 is the night's");
  hours.tz_offset = -360;  // Chicago: 22:01 UTC is 16:01 local
  expect(!night_now(true, at_2159 + 120, hours), "the night hours are the zone's");
  expect(!night_now(false, at_2159 + 120, hours), "no clock yet: day");

  // Before the display has read its settings, the panel changes nothing.
  expect(!settings_known(DisplaySettings{}), "no config read yet: unknown");
  expect(parse(R"({"data": {"theme": {"pack": "ember", "scheme": "dark"}}})", s) && settings_known(s),
         "a config with a pack: known");

  // What the panel says after a save.
  expect_eq(save_result(200), "Saved.", "saved");
  expect_eq(save_result(0), "Not saved: no answer from the server.", "no answer");
  expect_eq(save_result(-1), "Not saved: no answer from the server.", "a timeout (http_request's -1)");
  expect_eq(save_result(409), "Not saved: this display is not turned on in Admin.", "not active");
  expect_eq(save_result(404), "Not saved: the server answered 404.", "another status");

  if (failures) {
    std::printf("%d failure(s)\n", failures);
    return 1;
  }
  std::printf("test_settings_panel: ok\n");
  return 0;
}
