// The simulator's hostile answers (d1001-host.yaml, `make ... HOST_FIXTURE=huge|empty`): what a
// real server can send that the everyday fixture does not, to see every page hold up.
//   huge:  the longest names, emoji and mixed scripts, figures far past any real day, every list
//          at the firmware's cap (and past it, where the parser would count the rest), stale reads.
//   empty: nothing yet: zero and unknown figures, empty lists, sections the server could not read.
// Simulator only: d1001-host.yaml includes it, the device build does not.
#pragma once

#include <cmath>
#include <string>
#include <vector>

#include "big_cards.h"
#include "breakdown_view.h"
#include "host_view.h"
#include "insights_view.h"
#include "requests_view.h"
#include "sessions_view.h"
#include "today_view.h"
#include "trends_view.h"

namespace luxtokens_ui {

static const char *const LONG_REPO = "an-extremely-long-repository-name-for-the-monorepo-migration-2026-q4-final";
static const char *const LONG_HOST = "ci-runner-ephemeral-7f3c9a214b8e4d10.build.us-central1.internal.example.com";
static const char *const ODD_LABEL = "Überprüfe café → «naïve» “quoted” — 🔥 修正 مرحبا & <tag>";
static const char *const NEW_MODEL = "claude-mystery-9-9-experimental-preview-20270101";

inline void hostile_reads(const std::string &kind) {
  if (kind == "huge") {
    SessionsRead &s = sessions_read();
    s.sessions.clear();
    for (size_t i = 0; i < SESSIONS_MAX; i++) {
      Session x;
      x.session_id = "ffffffff-ffff-4fff-bfff-" + std::to_string(100000000000 + i);
      x.host = i % 2 ? LONG_HOST : "host10.example.net";
      x.repo = i % 3 ? LONG_REPO : ODD_LABEL;
      x.model = i % 4 == 3 ? NEW_MODEL : "claude-opus-5-5";
      x.last_seen = "2026-12-01T00:00:00Z";
      x.usd = 98765.4321;
      x.context_tokens = 9.9e6;
      x.hook_ms = 9.9e8;
      for (size_t k = 0; k < SUBAGENTS_MAX; k++) {
        Subagent a;
        a.label = k % 2 ? ODD_LABEL : LONG_REPO;
        a.model = NEW_MODEL;
        a.tokens = 1.2e6;
        a.at = "2026-12-01T00:00:00Z";
        x.subagents.push_back(a);
      }
      // Every agent the answer can carry, a point every minute, up to the parser's 100M tokens.
      for (size_t k = 0; k < CONTEXT_AGENTS_MAX; k++) {
        AgentStrip c;
        c.main = k == 0;
        c.label = k == 0 ? "main" : (k % 2 ? ODD_LABEL : LONG_REPO);
        for (int m = 0; m < CONTEXT_MINUTES; m++) c.points.push_back({m, (int)((m * 1667 + i * 997 + k * 4999) % 100001)});
        x.context.push_back(c);
      }
      s.sessions.push_back(x);
    }
    s.context_read = true;
    s.dropped = 17;

    InsightsRead &ins = insights_read();
    std::vector<InsightRow> *lists[4] = {&ins.hooks, &ins.tools, &ins.agents, &ins.skills};
    for (int l = 0; l < 4; l++) {
      lists[l]->clear();
      for (size_t i = 0; i < INSIGHT_ROWS_MAX; i++) {
        InsightRow r;
        r.name = i % 2 ? ODD_LABEL : LONG_REPO;
        r.runs = 9.9e9 - (double)i;
        r.total_ms = 9.9e11 - (double)i;
        r.failed = 9.9e8;
        r.p50_ms = 9.9e8;
        r.p90_ms = 9.9e9;
        r.hot = i % 3 == 0;
        lists[l]->push_back(r);
      }
    }
    ins.compactions = 9.9e9;
    ins.alerts.assign(INSIGHT_ALERTS_MAX, std::string("tool ") + LONG_REPO + ": " + ODD_LABEL + " failed 98,765 of 99,999 runs");
    ins.stale = true;
    ins.read_once = true;
    s.stale = true;

    RequestsRead &r = requests_read();
    r.requests.clear();
    for (size_t i = 0; i < REQUESTS_MAX; i++) {
      Request q;
      q.at = "2026-12-04T17:45:09.999999Z";
      q.model = i % 2 ? NEW_MODEL : "claude-opus-5-5";
      q.host = LONG_HOST;
      q.repo = i % 2 ? ODD_LABEL : LONG_REPO;
      q.usd = 12345.6789;
      q.output_tokens = 9.9e9;
      q.duration_ms = 9.9e8;
      q.context_tokens = 9.9e6;
      r.requests.push_back(q);
    }
    r.stale = true;

    TodayRead &t = today_read();
    t.cache.clear();
    t.latency.clear();
    t.tools.clear();
    t.code.clear();
    for (size_t i = 0; i < TODAY_ROWS_MAX; i++) {
      std::string model = i % 2 ? NEW_MODEL : "claude-opus-5-5";
      t.cache.push_back({model, 9.9e14, 100.0, 9876543.21});
      t.latency.push_back({model, 9.9e9, 9.9e8, 9.9e9, 9.9e9, 9.9e10});
      t.tools.push_back({i % 2 ? "mcp__a_very_long_server_name__and_an_even_longer_tool_name_here" : ODD_LABEL,
                         9.9e9, 9.9e9, 9.9e9, 9.9e12, 9.9e10});
      t.code.push_back({i % 2 ? LONG_REPO : ODD_LABEL, 9.9e9, 9.9e9, 9.9e9});
    }
    t.cache_hit = 100.0;
    t.cache_saved = 98765432.10;
    t.hook_runs = 9.9e12;
    t.hook_ms = 9.9e15;
    t.stale = true;

    HostsRead &h = hosts_read();
    h.hosts.resize(std::min(h.hosts.size(), (size_t)1));
    Host base = h.hosts.empty() ? Host() : h.hosts[0];
    h.hosts.clear();
    for (size_t i = 0; i < HOSTS_MAX; i++) {
      Host x = base;
      x.host = i % 2 ? LONG_HOST : ODD_LABEL;
      x.cores = 1024;
      x.mem_total_bytes = 64.0 * 1024 * 1024 * 1024 * 1024;
      x.mem_used_bytes = 70.0 * 1024 * 1024 * 1024 * 1024;  // more used than there is
      for (HostBand &b : x.cpu) {
        for (double &v : b.values) v *= 3;  // past 100%
      }
      if (i == 1) {  // off: its last figures are old, its sizes null
        x.reporting = false;
        x.cores = x.mem_used_bytes = x.mem_total_bytes = NAN;
      }
      h.hosts.push_back(x);
    }
    h.dropped = 40;
    h.stale = true;
  } else if (kind == "empty") {
    SessionsRead &s = sessions_read();
    s.sessions.clear();
    s.dropped = 0;
    requests_read().requests.clear();
    InsightsRead empty_day;   // read, nothing in the day: every list empty, no compaction
    empty_day.compactions = 0;
    empty_day.read_once = true;
    insights_read() = empty_day;
    TodayRead &t = today_read();
    t.cache_known = false;    // could not be read
    t.latency.clear();        // read, nothing yet
    t.tools_known = false;
    t.code.clear();
    t.hooks_known = false;
    t.cache_hit = t.cache_saved = NAN;
    hosts_read().hosts.clear();
  }
}

inline void hostile_breakdown(BreakdownRead &read, const std::string &kind) {
  if (kind == "huge") {
    read.rows.clear();
    for (int i = 0; i < 40; i++) read.rows.push_back({i % 2 ? LONG_REPO : ODD_LABEL, 9876543.21 / (i + 1)});
  } else if (kind == "empty") {
    read.rows.clear();
  }
}

inline void hostile_trends(TrendsRead &t, const std::string &kind) {
  if (kind == "huge") {
    t.series.clear();
    for (size_t s = 0; s < TREND_SERIES_MAX; s++) {
      std::string key = "s" + std::to_string(s);
      t.series.push_back({key, s % 2 ? LONG_REPO : ODD_LABEL, s < 5 ? "m-" + std::to_string(s + 1) : "seg-" + std::to_string(s - 4)});
    }
    for (TrendBar &b : t.bars) {
      b.parts.assign(TREND_SERIES_MAX, b.total * 1e5 / TREND_SERIES_MAX);
      b.total *= 1e5;
    }
    for (double &a : t.avg7) a *= 1e5;
    for (int i = 0; i < TREND_CARDS; i++) t.cards[i] = {9.9e14, 1.0, 9.9e13, true};
    t.cards[5] = {100.0, 0.1, 99900.0, true};  // a percent, held to 0-100 by the parser
    for (TrendPulse &p : t.pulse) {
      for (int i = 0; i < TREND_CARDS; i++) p.cards[i] = {9.9e14, 1.0, 99999999.0, true};
      p.cards[5] = {100.0, 0.1, 99900.0, true};
    }
    t.run_rate = 9.9e14;
    for (auto &row : t.hour_week) {
      for (double &v : row) v *= 1e5;
    }
    for (TrendDay &d : t.calendar) d.value *= 1e5;
    t.stale = true;
  } else if (kind == "empty") {
    for (TrendBar &b : t.bars) {
      b.parts.assign(b.parts.size(), 0.0);
      b.total = 0;
    }
    t.avg7.clear();
    for (int i = 0; i < TREND_CARDS; i++) t.cards[i] = {0, NAN, NAN, false};
    t.pulse.clear();
    t.run_rate = NAN;
    for (auto &row : t.hour_week) {
      for (double &v : row) v = 0;
    }
    for (TrendDay &d : t.calendar) {
      d.value = 0;
      d.has_data = false;
    }
  } else if (kind == "nohours") {
    for (auto &row : t.hour_week) {
      for (double &v : row) v = 0;
    }
    t.hours_known = false;
    t.hours_note = "The hours cannot show this filter: a day in the range had too many names to keep apart, and some it "
                   "may choose are counted together as (all others).";
  }
}

inline void hostile_month(MonthRead &r, const std::string &kind) {
  if (kind == "huge") {
    for (MonthBar &b : r.bars) b.total *= 1e5;
    r.month = 9.9e14;
    r.previous = 1.0;
    r.change = 99999999.0;
    r.run_rate = 9.9e14;
    r.stale = true;
  } else if (kind == "empty") {
    for (MonthBar &b : r.bars) b.total = NAN;
    r.month = NAN;
    r.previous = NAN;
    r.change = NAN;
    r.run_rate = NAN;
  }
}

}  // namespace luxtokens_ui
