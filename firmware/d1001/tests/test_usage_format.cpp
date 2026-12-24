// usage_format.h shows what the server sends exactly as the web page does
// (app/web/template_filters.py): money, percentages, the read's local time, and the theme's
// colours. Run with `make unit`.
#include <cassert>
#include <cmath>
#include <cstdio>
#include <string>

#include "../common/d1001/usage_format.h"

using namespace luxtokens_ui;

static int failures = 0;

static void expect(const std::string &got, const std::string &want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
    failures++;
  }
}

static void expect_hex(uint32_t got, uint32_t want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %06X, want %06X\n", what, (unsigned)got, (unsigned)want);
    failures++;
  }
}

static void expect_bool(bool got, bool want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %d, want %d\n", what, got, want);
    failures++;
  }
}

static void expect_int(long long got, long long want, const char *what) {
  if (got != want) {
    std::printf("FAIL %s: got %lld, want %lld\n", what, got, want);
    failures++;
  }
}

int main() {
  clock_12h() = false;  // the 24h form; test_usage_format checks the 12h one too
  // Money: to the cent, thousands separated, the web page's usd filter.
  expect(usd(0.06), "$0.06", "usd cents");
  expect(usd(659.02), "$659.02", "usd hundreds");
  expect(usd(1234.5), "$1,234.50", "usd thousands");
  expect(usd(1234567.0), "$1,234,567.00", "usd millions");
  expect(usd(0.0), "$0.00", "usd zero");
  expect(usd(-0.12), "-$0.12", "usd negative");
  expect(usd(-0.001), "$0.00", "usd rounds to zero, never -$0.00");
  // As Python formats the same double: f"{999.995:,.2f}" is 1,000.00.
  expect(usd(999.995), "$1,000.00", "usd rounds up across a thousand");
  expect(usd(NAN), "–", "usd unknown");

  // Percent: whole, as pct0.
  expect(pct0(62.6), "63%", "pct0 rounds");
  expect(pct0(NAN), "–", "pct0 unknown");

  // The read's time, shifted into the display's zone and wrapped across midnight.
  expect(local_hhmm("2026-12-04T17:45:21Z", -360), "11:45", "local Chicago");
  expect(local_hhmm("2026-12-04T03:10:00Z", -360), "21:10", "local wraps back a day");
  expect(local_hhmm("2026-12-04T23:30:00Z", 60), "00:30", "local wraps forward a day");
  expect(local_hhmm("", 0), "", "local empty");
  expect(local_hhmm("not a time", 0), "", "local unparsable");
  // An instant written with an offset is the same instant: 11:45-06:00 is 17:45Z.
  expect(local_hhmm("2026-12-04T11:45:21-06:00", -360), "11:45", "local from an offset instant");
  expect(local_hhmm("2026-12-04T17:45:21.5Z", 0), "17:45", "local with a fraction");
  expect(local_hhmm("2026-12-04T17:45:21", 0), "", "local refuses an instant with no zone");

  // The palette: a CSS variable's colour, or the fallback when it is missing or malformed.
  std::string pal = R"({"bg": "#0d1014", "seg-2": "#6aa9e9", "accent":"#E8A54B", "bad": "#12zz56"})";
  expect_hex(colour(pal, "bg", 0), 0x0d1014, "colour bg");
  expect_hex(colour(pal, "seg-2", 0), 0x6aa9e9, "colour hyphenated name");
  expect_hex(colour(pal, "accent", 0), 0xe8a54b, "colour upper-case hex, no space");
  expect_hex(colour(pal, "bad", 0x111111), 0x111111, "colour malformed falls back");
  expect_hex(colour(pal, "text", 0x222222), 0x222222, "colour missing falls back");
  expect_hex(colour("", "bg", 0x333333), 0x333333, "colour no palette falls back");
  // "seg-1" must not match inside "seg-12".
  expect_hex(colour(R"({"seg-12": "#aaaaaa"})", "seg-1", 0x444444), 0x444444, "colour exact name");

  // The server's UTC time as epoch seconds, never shifted by the device's TZ.
  if (utc_epoch(1970, 1, 1, 0, 0, 0) != 0 || utc_epoch(2026, 12, 4, 17, 45, 21) != 1796406321LL ||
      utc_epoch(2024, 2, 29, 23, 59, 59) != 1709251199LL || utc_epoch(2000, 3, 1, 0, 0, 0) != 951868800LL) {
    std::printf("FAIL utc_epoch\n");
    failures++;
  }
  // An error's detail in the telemetry JSON: quotes, backslashes and controls escaped.
  expect(json_escape("HTTP 503"), "HTTP 503", "json_escape plain");
  expect(json_escape("say \"hi\" \\ now\n"), "say \\\"hi\\\" \\\\ now\\u000a", "json_escape specials");

  // The rows' formats, each checked against the web page's own function on the same input
  // (template_filters.py, dashboard_view_service.py).
  expect(ktokens(145000), "145.0k", "ktokens 145000");
  expect(ktokens(93600), "93.6k", "ktokens 93600");
  expect(ktokens(1234567), "1,234.6k", "ktokens 1234567");
  expect(ktokens(0), "0.0k", "ktokens 0");
  expect(ktokens(999), "1.0k", "ktokens 999");
  expect(ktokens(-1500), "-1.5k", "ktokens -1500");
  expect(ktokens(849950.0), "850.0k", "ktokens 849950.0");
  expect(ktokens(1000000000000.0), "1,000,000,000.0k", "ktokens 1000000000000.0");
  expect(count(1124), "1,124", "count 1124");
  expect(count(0), "0", "count 0");
  expect(count(2.5), "2", "count 2.5");
  expect(count(3.5), "4", "count 3.5");
  expect(count(1234567.0), "1,234,567", "count 1234567.0");
  expect(count(-1234), "-1,234", "count -1234");
  expect(compact(238077), "238k", "compact 238077");
  expect(compact(55534265), "55.5M", "compact 55534265");
  expect(compact(999960), "1.0M", "compact 999960");
  expect(compact(99960), "100k", "compact 99960");
  expect(compact(999), "999", "compact 999");
  expect(compact(0), "0", "compact 0");
  expect(compact(1500), "1.5k", "compact 1500");
  expect(compact(-340), "-340", "compact -340");
  expect(compact(999.6), "1.0k", "compact 999.6");
  expect(signed_count(1200, "+"), "+1.2k", "signed 1200");
  expect(signed_count(-340, "+"), "+-340", "signed -340");
  expect(duration(640), "640ms", "duration 640");
  expect(duration(999.4), "999ms", "duration 999.4");
  expect(duration(999.5), "1.0s", "duration 999.5");
  expect(duration(1000), "1.0s", "duration 1000");
  expect(duration(6100), "6.1s", "duration 6100");
  expect(duration(59949), "59.9s", "duration 59949");
  expect(duration(59960), "1.0m", "duration 59960");
  expect(duration(744000), "12.4m", "duration 744000");
  expect(duration(3599000), "1.0h", "duration 3599000");
  expect(duration(3600000), "1.0h", "duration 3600000");
  expect(duration(5400000), "1.5h", "duration 5400000");
  expect(duration(0), "0ms", "duration 0");
  expect_bool(context_hot(849950), true, "context_hot 849950");
  expect_bool(context_hot(849949), false, "context_hot 849949");
  expect_bool(context_hot(850000), true, "context_hot 850000");
  expect_bool(context_hot(10), false, "context_hot 10");
  expect_bool(context_hot(0), false, "context_hot 0");
  expect(model_name("claude-opus-5-5"), "opus-5-5", "model_name claude-opus-5-5");
  expect_int(model_color("claude-opus-5-5"), 1, "model_color claude-opus-5-5");
  expect(model_name("claude-sonnet-5-5"), "sonnet-5-5", "model_name claude-sonnet-5-5");
  expect_int(model_color("claude-sonnet-5-5"), 2, "model_color claude-sonnet-5-5");
  expect(model_name("claude-haiku-5-5"), "haiku-5-5", "model_name claude-haiku-5-5");
  expect_int(model_color("claude-haiku-5-5"), 3, "model_color claude-haiku-5-5");
  expect(model_name("claude-fable-5-2"), "fable-5-2", "model_name claude-fable-5-2");
  expect_int(model_color("claude-fable-5-2"), 4, "model_color claude-fable-5-2");
  expect(model_name("gpt-4"), "gpt-4", "model_name gpt-4");
  expect_int(model_color("gpt-4"), 5, "model_color gpt-4");
  expect(model_name("(none)"), "", "model_name (none)");
  expect_int(model_color("(none)"), 5, "model_color (none)");
  expect(model_name(""), "", "model_name ");
  expect_int(model_color(""), 5, "model_color ");
  expect(usd_fine(0.098), "$0.098", "usd_fine 0.098");
  expect(usd_fine(1.2044), "$1.204", "usd_fine 1.2044");
  expect(usd_fine(1.2045), "$1.204", "usd_fine 1.2045");
  expect(usd_fine(0.0), "$0.000", "usd_fine 0.0");
  expect(usd_fine(-0.0004), "$0.000", "usd_fine -0.0004");
  expect(usd_fine(-0.12), "-$0.120", "usd_fine -0.12");
  expect(usd_fine(1234.5678), "$1,234.568", "usd_fine 1234.5678");
  expect(usd_fine(0.0005), "$0.001", "usd_fine 0.0005");
  expect(usd_fine(0.0015), "$0.002", "usd_fine 0.0015");
  expect(secs(6100), "6.1", "secs 6100");
  expect(secs(12000), "12.0", "secs 12000");
  expect(secs(0), "0.0", "secs 0");
  expect(secs(49), "0.0", "secs 49");
  expect(secs(50), "0.1", "secs 50");
  expect(secs(150), "0.1", "secs 150");
  expect(secs(250), "0.2", "secs 250");
  expect(secs(1234567), "1234.6", "secs 1234567");
  expect(secs(999949), "999.9", "secs 999949");
  expect(usd_fine(NAN), "–", "usd_fine unknown");
  expect(secs(NAN), "–", "secs unknown");
  expect(local_hhmm_at(1796406321LL, -360), "11:45", "local_hhmm_at Chicago");
  expect(local_hhmm_at(-30, 0), "23:59", "local_hhmm_at before 1970 floors");
  expect(ktokens(NAN), "–", "ktokens unknown");
  expect(count(INFINITY), "–", "count unknown");
  expect(compact(NAN), "–", "compact unknown");
  expect(signed_count(NAN, "+"), "–", "signed unknown, never +–");
  expect(duration(NAN), "–", "duration unknown");
  expect_bool(context_hot(NAN), false, "context_hot unknown");

  // How long ago, in its largest whole unit (the web page's age).
  expect(age(36), "36s", "age seconds");
  expect(age(59), "59s", "age under a minute");
  expect(age(60), "1m", "age a minute");
  expect(age(3599), "59m", "age under an hour");
  expect(age(7300), "2h", "age hours");
  expect(age(3 * 86400 + 5), "3d", "age days");
  expect(age(-12), "0s", "age ahead of now");

  // The server's instants: Z or an offset, with or without a fraction.
  long long at = 0;
  expect_bool(iso_epoch("2026-12-04T17:45:21Z", &at), true, "iso Z parses");
  expect_int(at, 1796406321LL, "iso Z");
  expect_bool(iso_epoch("2026-12-04T17:45:21.123456Z", &at), true, "iso fraction parses");
  expect_int(at, 1796406321LL, "iso fraction");
  expect_bool(iso_epoch("2026-12-04T17:45:21+00:00", &at), true, "iso +00:00 parses");
  expect_int(at, 1796406321LL, "iso +00:00");
  expect_bool(iso_epoch("2026-12-04T11:45:21.5-06:00", &at), true, "iso offset parses");
  expect_int(at, 1796406321LL, "iso -06:00 is the same instant");
  expect_bool(iso_epoch("2026-12-04T17:45:21", &at), false, "iso without a zone refused");
  expect_bool(iso_epoch("2026-12-04 17:45:21Z", &at), false, "iso without T refused");
  expect_bool(iso_epoch("", &at), false, "iso empty refused");
  expect_bool(iso_epoch("2026-13-04T17:45:21Z", &at), false, "iso month 13 refused");
  expect_bool(iso_epoch("2026-12-04T17:45:21Zjunk", &at), false, "iso trailing junk refused");

  // A palette key: the device's palette first, Ember dark until it has one, the accent for a key
  // neither defines.
  expect_hex(theme_colour("", "m-2"), 0x6fc3ea, "Ember's m-2 before a palette");
  expect_hex(theme_colour(R"({"m-2": "#123456"})", "m-2"), 0x123456, "the palette's m-2");
  expect_hex(theme_colour("", "h4"), 0xfec675, "Ember's h4");
  expect_hex(theme_colour("", "c-unknown"), 0xe8a54b, "an unknown key is the accent");
  expect_hex(theme_colour("", "track"), 0xe8a54b, "track is not a theme key");

  // The theme styles' roles (theme_styles.h): Ember dark before a palette, the palette's after.
  {
    ThemeColours ember_dark = theme_colours("");
    expect_hex(ember_dark.page, 0x0d1014, "page is Ember's bg before a palette");
    expect_hex(ember_dark.rule, 0x222a33, "rule is Ember's line before a palette");
    expect_hex(ember_dark.dim, 0x7d8a98, "dim is Ember's dim before a palette");
    expect_hex(ember_dark.text, 0xd6dde5, "text is Ember's text before a palette");
    expect_hex(ember_dark.accent, 0xe8a54b, "accent is Ember's accent before a palette");
    expect_hex(ember_dark.accent_2, 0xfd9189, "accent-2 is Ember's accent-2 before a palette");
    expect_hex(theme_colours(R"({"accent":"#112233","accent-2":"#445566"})").accent_2, 0x445566,
               "accent-2 is the palette's");
    // The glow finish: on in a dark theme, off in a light one.
    expect_hex(ember_dark.glow, 1, "a dark theme glows");
    expect_hex(ember_dark.page_top, mix_rgb(0xe8a54b, 0x0d1014, 0.20), "its page's top tinted with 20% of the accent");
    expect_hex(ember_dark.edge, mix_rgb(0xe8a54b, 0x222a33, 0.38), "its cards edged in 38% of the accent");
    // A chosen button (.on), in every theme: the accent into 45% of it mixed with accent-2.
    expect_hex(ember_dark.on_end, mix_rgb(0xe8a54b, 0xfd9189, 0.45), "a chosen button runs to 45% accent, 55% accent-2");
    ThemeColours light = theme_colours(R"({"bg":"#fbf8f3","line":"#e2dccf","dim":"#6b6357","text":"#2a251e"})");
    expect_hex(light.page, 0xfbf8f3, "page is the palette's bg");
    expect_hex(light.rule, 0xe2dccf, "rule is the palette's line");
    expect_hex(light.dim, 0x6b6357, "dim is the palette's dim");
    expect_hex(light.text, 0x2a251e, "text is the palette's text");
    expect_hex(light.glow, 0, "a light theme does not glow");
    expect_hex(light.page_top, 0xfbf8f3, "its page untinted");
    expect_hex(light.edge, 0xe2dccf, "its cards edged in the line");
    expect_hex(light.on_end, mix_rgb(0xe8a54b, 0xfd9189, 0.45), "a light theme's chosen button the same two tones");
    ThemeColours partial = theme_colours(R"({"bg":"#ffffff"})");
    expect_hex(partial.page, 0xffffff, "a palette's bg");
    expect_hex(partial.dim, 0x7d8a98, "Ember's dim for a key the palette lacks");
  }

  // Server text in a recolor label: a '#' can never open or close a colour.
  expect(recolor_safe("repo#1"), "repo 1", "recolor_safe hash");
  expect(recolor_safe("#FF0000 red#"), " FF0000 red ", "recolor_safe colour command");
  expect(coloured(0xe0675a, "851.0k"), "#E0675A 851.0k#", "coloured run");
  expect(coloured(0x4fc08d, "a#b"), "#4FC08D a b#", "coloured run with a hash");

  // Long server text cut to a column, never inside a UTF-8 character.
  expect(clip("luxtokens", 20), "luxtokens", "clip fits");
  expect(clip("luxtokens-firmware", 8), "luxto…", "clip cut, the … counted");
  expect(clip("abécd", 5), "ab…", "clip never splits a character");
  expect(clip("anything", 0), "", "clip to nothing");

  expect(host_short("host10.example.net"), "host10", "host_short");
  expect(host_short("host10"), "host10", "host_short bare");
  expect(host_short(""), "", "host_short empty");

  // compact_figure: a figure too wide for its column, its number compact.
  expect(compact_figure("$98,765.43"), "$98.8k", "money compact");
  expect(compact_figure("-$98,765.43"), "-$98.8k", "negative money compact");
  expect(compact_figure("9,900,000,000"), "9.9B", "count compact");
  expect(compact_figure("99000"), "99.0k", "a plain number");
  expect(compact_figure("2750.0h"), "2.8kh", "a duration in hours");
  expect(compact_figure("$12,345.679"), "$12.3k", "three places");
  expect(compact_figure("100.0%"), "100.0%", "under 1,000 unchanged");
  expect(compact_figure("$9.84"), "$9.84", "small money unchanged");
  expect(compact_figure("$808.38"), "$808", "hundreds of dollars without their cents");
  expect(compact_figure("-$808.38"), "-$808", "negative hundreds without their cents");
  expect(compact_figure("$999.99"), "$1.0k", "rounded up to a thousand");
  expect(compact_figure("9,900.0k"), "9,900.0k", "a unit of size already");
  expect(compact_figure("+9.9B"), "+9.9B", "compact already");
  expect(compact_figure("1.8s / 5.2s"), "1.8s / 5.2s", "two figures");
  expect(compact_figure("luxtokens"), "luxtokens", "text");
  expect(compact_figure("ab1234cd"), "ab1234cd", "text around a number");
  expect(compact_figure("–"), "–", "unknown");
  expect(compact_figure(""), "", "empty");

  // The 12h form (time_format "12h", the default) and the 24h one.
  set_time_format("12h");
  expect(clock_text(14, 30), "2:30 PM", "12h afternoon");
  expect(clock_text(0, 5), "12:05 AM", "12h midnight");
  expect(clock_text(12, 0), "12:00 PM", "12h noon");
  expect(clock_text(9, 7), "9:07 AM", "12h morning");
  expect(local_hhmm("2026-12-04T17:45:21Z", -360), "11:45 AM", "12h local Chicago");
  expect(hour_label(0), "12a", "12h hour midnight");
  expect(hour_label(15), "3p", "12h hour afternoon");
  expect(hour_label(12), "12p", "12h hour noon");
  set_time_format("bogus");
  expect(clock_text(14, 30), "2:30 PM", "anything but 24h is 12h");
  set_time_format("24h");
  expect(clock_text(14, 30), "14:30", "24h");
  expect(clock_text(0, 5), "00:05", "24h midnight");
  expect(hour_label(9), "09", "24h hour");
  expect(clock_text(25, 61), "01:01", "wrapped into a day");

  if (failures) {
    std::printf("%d failed\n", failures);
    return 1;
  }
  std::printf("usage_format: all passed\n");
  return 0;
}
