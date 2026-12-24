// make dev-check: every answer `make dev-answers` saved from dev (<dir>/<name>.json) read by the
// device's own parser for its route (answers.h). Prints one line per answer and fails when any is
// not JSON, its parser refuses it, or its name matches no route the firmware reads. Prints no
// answer's content: dev's answers name real hosts, repos and accounts.
#include <dirent.h>

#include <cstdio>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "../common/d1001/answers.h"
#include "../common/d1001/config_version.h"
#include "../common/d1001/settings_panel.h"

using namespace luxtokens_ui;

static bool starts(const std::string &s, const char *prefix) { return s.rfind(prefix, 0) == 0; }

// The parser for the answer saved as `name`, run on `env`; "" when it read, else why not.
static std::string check(const std::string &name, JsonObject env) {
  bool ok;
  std::string by;
  if (name == "config") {
    // /config is read by base-d1001.yaml's do_fetch_config; here, that it names its version and
    // that the gear panel (settings_panel.h) finds the display's theme among the packs it lists.
    DisplaySettings s;
    ok = parse_display_settings(env["data"].as<JsonObjectConst>(), s);
    if (ok && !settings_known(s)) return "names no theme pack";
    if (ok && (s.packs.size() < 2 || env["data"]["theme_packs"].isNull())) return "lists no theme_packs to choose from";
    // What the night hours do (rotation.h night_mode_from): the server names one the firmware knows.
    std::string nm = env["data"]["night_mode"].is<const char *>() ? env["data"]["night_mode"].as<std::string>() : "";
    if (ok && nm != "dim" && nm != "off" && nm != "clock" && nm != "red_clock") return "names no night_mode the display knows";
    // Every page it lists is one the firmware draws.
    JsonArray pages = env["data"]["pages"];
    for (JsonVariant p : pages) {
      if (ok && screens_for(p.as<std::string>()).empty()) return "lists page '" + p.as<std::string>() + "', which no screen draws";
    }
  } else if (name == "overview") {
    OverviewRead r;
    ok = parse_overview(env, r);
  } else if (name == "sessions") {
    SessionsRead r;
    ok = parse_sessions(env, r);
  } else if (name == "requests") {
    RequestsRead r;
    ok = parse_requests(env, r);
  } else if (name == "today") {
    TodayRead r;
    ok = parse_today(env, r);
  } else if (name == "month") {
    MonthRead r;
    ok = parse_month(env, r);
  } else if (name == "insights") {
    InsightsRead r;
    ok = parse_insights(env, r);
  } else if (starts(name, "breakdown-")) {
    BreakdownRead r;
    ok = parse_breakdown(env, r, by);
    if (ok && by != name.substr(10)) return "answers for split '" + by + "'";
  } else if (starts(name, "hosts-")) {
    HostsRead r;
    ok = parse_hosts(env, r);
  } else if (starts(name, "trends-")) {
    TrendsRead r;
    ok = parse_trends(env, r);
  } else {
    return "no route the firmware reads";
  }
  if (!ok) return "the parser refused it";
  if (!valid_config_version(answer_config_version(env))) return "no valid config_version";
  return "";
}

int main(int argc, char **argv) {
  if (argc != 2) {
    std::fprintf(stderr, "usage: dev_check <answers dir>\n");
    return 2;
  }
  std::string dir = argv[1];
  DIR *d = opendir(dir.c_str());
  if (d == nullptr) {
    std::printf("no answers in %s: run make dev-answers\n", dir.c_str());
    return 1;
  }
  std::vector<std::string> names;
  while (dirent *e = readdir(d)) {
    std::string f = e->d_name;
    if (f.size() > 5 && f.compare(f.size() - 5, 5, ".json") == 0) names.push_back(f.substr(0, f.size() - 5));
  }
  closedir(d);
  int bad = 0;
  for (const std::string &name : names) {
    std::ifstream file(dir + "/" + name + ".json");
    std::string body((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>());
    JsonDocument doc;
    std::string why = deserializeJson(doc, body) ? "not JSON" : check(name, doc.as<JsonObject>());
    std::printf("%-6s %s%s%s\n", why.empty() ? "read" : "FAIL", name.c_str(), why.empty() ? "" : ": ", why.c_str());
    if (!why.empty()) bad++;
  }
  if (names.empty()) {
    std::printf("no answers in %s: run make dev-answers\n", dir.c_str());
    return 1;
  }
  std::printf("%d of %zu answers the firmware could not read\n", bad, names.size());
  return bad ? 1 : 0;
}
