// The claim code's font draws every character a claim code can hold. A font is subset to its
// glyphs (common/fonts.yaml), and a character it lacks draws as nothing: a code shown with a gap
// cannot be typed. The alphabet is the server's (app/services/core/device_core_service.py
// CLAIM_ALPHABET; docs/API.md: A-Z and 2-9 without O, I, 0, 1). Run with `make unit`, from
// firmware/d1001.
#include <cstdio>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

static const char *const CLAIM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";

int main() {
  std::ifstream f("common/fonts.yaml");
  std::stringstream s;
  s << f.rdbuf();
  std::string fonts = s.str();
  int failures = 0;
  size_t at = fonts.find("id: font_onb_hero");
  size_t glyphs = at == std::string::npos ? std::string::npos : fonts.find("glyphs:", at);
  if (glyphs == std::string::npos) {
    std::printf("FAIL font_onb_hero and its glyphs are not in common/fonts.yaml\n");
    return 1;
  }
  std::string line = fonts.substr(glyphs, fonts.find('\n', glyphs) - glyphs);
  for (const char *c = CLAIM_ALPHABET; *c; c++) {
    if (line.find(*c) == std::string::npos) {
      std::printf("FAIL font_onb_hero cannot draw '%c', which a claim code can hold\n", *c);
      failures++;
    }
  }
  // The figure fonts draw every character a figure can hold: usd() and compact()
  // (usage_format.h), whose units run to P (1e15).
  static const char *const FIGURE_CHARS = "0123456789$.,-+%kMBTP";
  for (const char *font : {"font_fig_xl", "font_fig_xxl", "font_fig_lg", "font_fig_md", "font_fig_sm", "font_web_stat"}) {
    size_t f_at = fonts.find(std::string("id: ") + font + "\n");
    size_t f_glyphs = f_at == std::string::npos ? std::string::npos : fonts.find("glyphs:", f_at);
    if (f_glyphs == std::string::npos) {
      std::printf("FAIL %s and its glyphs are not in common/fonts.yaml\n", font);
      failures++;
      continue;
    }
    std::string set = fonts.substr(f_glyphs, fonts.find('\n', f_glyphs) - f_glyphs);
    for (const char *c = FIGURE_CHARS; *c; c++) {
      if (set.find(*c) == std::string::npos) {
        std::printf("FAIL %s cannot draw '%c', which a figure can hold\n", font, *c);
        failures++;
      }
    }
  }

  // CLOCK's time font draws every character clock_face can write (clock_view.h).
  {
    size_t f_at = fonts.find("id: font_clock\n");
    size_t f_glyphs = f_at == std::string::npos ? std::string::npos : fonts.find("glyphs:", f_at);
    std::string set = f_glyphs == std::string::npos ? "" : fonts.substr(f_glyphs, fonts.find('\n', f_glyphs) - f_glyphs);
    for (const char *c = "0123456789:"; *c; c++) {
      if (set.find(*c) == std::string::npos) {
        std::printf("FAIL font_clock cannot draw '%c', which the clock can show\n", *c);
        failures++;
      }
    }
  }

  // The card figure font also draws WHEN's insights (trends_view.h when_insights): the weekday
  // names and a 12h hour's a or p.
  {
    size_t f_at = fonts.find("id: font_web_stat\n");
    size_t f_glyphs = f_at == std::string::npos ? std::string::npos : fonts.find("glyphs:", f_at);
    std::string set = f_glyphs == std::string::npos ? "" : fonts.substr(f_glyphs, fonts.find('\n', f_glyphs) - f_glyphs);
    for (const char *c = "MonTueWedThuFriSatSunap"; *c; c++) {
      if (set.find(*c) == std::string::npos) {
        std::printf("FAIL font_web_stat cannot draw '%c', which an insight can hold\n", *c);
        failures++;
      }
    }
  }

  // The fonts that show the server's text (repo, host, model and subagent names, the display's
  // name) draw printable ASCII, the accented letters of Latin-1 and Latin Extended-A, and the
  // punctuation and arrows written in prose. Other scripts (CJK, Arabic, emoji) draw as boxes.
  std::string text_chars;
  for (int c = 0x21; c < 0x7f; c++) text_chars += (char)c;
  auto utf8 = [](unsigned cp) {
    std::string s;
    if (cp < 0x800) {
      s += (char)(0xC0 | (cp >> 6));
      s += (char)(0x80 | (cp & 0x3F));
    } else {
      s += (char)(0xE0 | (cp >> 12));
      s += (char)(0x80 | ((cp >> 6) & 0x3F));
      s += (char)(0x80 | (cp & 0x3F));
    }
    return s;
  };
  std::vector<unsigned> wide;
  for (unsigned cp = 0xA1; cp <= 0x17F; cp++) {
    // The soft hyphen draws nothing; ŉ is deprecated; Ĳ ĳ are written IJ (JetBrains Mono has none).
    if (cp != 0xAD && cp != 0x149 && cp != 0x132 && cp != 0x133) wide.push_back(cp);
  }
  for (unsigned cp : {0x2013u, 0x2014u, 0x2018u, 0x2019u, 0x201Cu, 0x201Du, 0x2022u, 0x2026u, 0x20ACu, 0x2190u,
                      0x2191u, 0x2192u, 0x2193u}) {
    wide.push_back(cp);
  }
  for (const char *font : {"font_label", "font_web_h", "font_web_head", "font_web_text", "font_web_mono"}) {
    size_t f_at = fonts.find(std::string("id: ") + font + "\n");
    size_t f_glyphs = f_at == std::string::npos ? std::string::npos : fonts.find("glyphs:", f_at);
    size_t f_end = f_glyphs == std::string::npos ? std::string::npos : fonts.find("  - file:", f_glyphs);
    if (f_glyphs == std::string::npos) {
      std::printf("FAIL %s and its glyphs are not in common/fonts.yaml\n", font);
      failures++;
      continue;
    }
    std::string set = fonts.substr(f_glyphs, f_end == std::string::npos ? std::string::npos : f_end - f_glyphs);
    int missing = 0;
    for (char c : text_chars) {
      if (set.find(c) == std::string::npos) missing++;
    }
    for (unsigned cp : wide) {
      if (set.find(utf8(cp)) == std::string::npos) missing++;
    }
    if (missing) {
      std::printf("FAIL %s lacks %d character(s) server text can hold\n", font, missing);
      failures++;
    }
  }

  if (failures) {
    std::printf("test_fonts: %d failure(s)\n", failures);
    return 1;
  }
  std::printf("fonts: all passed\n");
  return 0;
}
