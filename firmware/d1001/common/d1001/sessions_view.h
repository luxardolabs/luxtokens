// ACTIVE NOW (page_sessions.yaml): GET /api/v1/usage/sessions as the web page's "active now"
// section draws it (app/templates/web/partials/panel.html, dashboard_view_service._active), and
// the detail a tap on a session opens. Plain C++ with no LVGL, checked by tests/test_sessions_view.cpp.
#pragma once

#include <cmath>
#include <string>
#include <vector>

#include "band_rows.h"
#include "usage_format.h"

namespace luxtokens_ui {

// The most sessions, and subagents per session, the display keeps from one answer; the rest are
// counted, so the page can say how many it left off.
static const size_t SESSIONS_MAX = 32;
static const size_t SUBAGENTS_MAX = 12;

struct Subagent {
  std::string label, model, at;
  double tokens = NAN;  // its context size; NaN when the server could not read it
};

// The answer's context over the last hour (UsageSessions.context_start, UsageSession.context):
// CONTEXT_MINUTES minutes, the last the one read_at falls in, at most CONTEXT_AGENTS_MAX agents a
// session, each point [minute, its largest context in thousands of tokens].
static const int CONTEXT_MINUTES = 60;
static const size_t CONTEXT_AGENTS_MAX = 4;

struct AgentStrip {
  std::string label;  // "main", or the subagent's label
  std::string model;  // the agent's model; empty when the answer does not send it
  bool main = false;
  std::vector<std::pair<int, int>> points;  // [minute 0..59, k], oldest first, one a minute
};

struct Session {
  std::string session_id, host, repo, model, last_seen;  // model empty: no main request seen
  double usd = NAN, context_tokens = NAN, hook_ms = NAN;
  std::vector<Subagent> subagents;
  size_t subagents_dropped = 0;
  std::vector<AgentStrip> context;
};

// The last GET /usage/sessions read and the open detail. Kept here, as status_line.h keeps its
// state, because ESPHome declares globals before it includes this header.
struct SessionsRead {
  std::vector<Session> sessions;
  size_t dropped = 0;  // sessions past SESSIONS_MAX the answer also had
  std::string read_at;
  bool stale = false;
  bool context_read = false;  // the answer had the hour (context_start not null)
  std::string detail_id;  // the session whose detail is open; empty when none is
};

inline SessionsRead &sessions_read() {
  static SessionsRead r;
  return r;
}

// One line of the table: a session's own row, or one of its subagents under it.
struct ActiveRow {
  size_t session = 0;  // index into the sessions, for tap-to-detail
  bool sub = false;
  std::string host, repo, id, model, seen, context, hooks, cost;
  int model_colour = 5;  // the --m-N index
  bool context_hot = false;
  double context_tokens = NAN;  // what its bar shows; NaN with no context to show
  bool more = false;  // the closing "+N more" line when the page cannot hold every row
};

// The table's rows, in the server's order (each session then its subagents), at most `max_rows`:
// when they do not all fit, the last line says how many sessions were left off (a session counts
// when its own row is not shown). `now` is the epoch the ages are measured from.
inline std::vector<ActiveRow> active_rows(const std::vector<Session> &sessions, size_t dropped,
                                          long long now, size_t max_rows) {
  std::vector<ActiveRow> all;
  for (size_t i = 0; i < sessions.size(); i++) {
    const Session &s = sessions[i];
    ActiveRow r;
    r.session = i;
    r.host = host_short(s.host);
    r.repo = s.repo;
    r.id = first_chars(s.session_id, 4) + "…";
    r.model = model_name(s.model);
    r.model_colour = model_color(s.model);
    long long seen = 0;
    r.seen = iso_epoch(s.last_seen, &seen) ? age(now - seen) : UNKNOWN;
    // The main agent's context shows once a main request was seen, as main_seen on the web page.
    bool main_seen = !s.model.empty();
    r.context = main_seen ? ktokens(s.context_tokens) : "";
    r.context_hot = main_seen && context_hot(s.context_tokens);
    r.context_tokens = main_seen ? s.context_tokens : NAN;
    r.hooks = duration(s.hook_ms);
    r.cost = usd(s.usd);
    all.push_back(r);
    for (const Subagent &a : s.subagents) {
      ActiveRow sub;
      sub.session = i;
      sub.sub = true;
      sub.repo = "↳ " + a.label;
      sub.model = model_name(a.model);
      sub.model_colour = model_color(a.model);
      sub.context = ktokens(a.tokens);
      sub.context_hot = context_hot(a.tokens);
      sub.context_tokens = a.tokens;
      all.push_back(sub);
    }
  }
  if (max_rows == 0) return {};
  if (all.size() <= max_rows && dropped == 0) return all;
  size_t keep = std::min(all.size(), max_rows - 1);
  std::vector<ActiveRow> out(all.begin(), all.begin() + keep);
  size_t shown_sessions = 0;
  for (const ActiveRow &r : out) {
    if (!r.sub) shown_sessions++;
  }
  size_t left = sessions.size() - shown_sessions + dropped;
  ActiveRow more;
  more.more = true;
  more.repo = left > 0 ? "+" + std::to_string(left) + (left == 1 ? " more session" : " more sessions")
                       : "+" + std::to_string(all.size() - keep) + " more subagents";
  out.push_back(more);
  return out;
}

// The detail a tap on a session opens: what the table cuts short, in full.
struct DetailLine {
  std::string label, value;
  bool hot = false;
};

inline std::vector<DetailLine> session_detail(const Session &s, long long now, int tz_offset_minutes) {
  std::vector<DetailLine> out;
  out.push_back({"session", s.session_id});
  out.push_back({"host", s.host});
  out.push_back({"repo", s.repo});
  out.push_back({"model", s.model.empty() ? std::string("no main request yet") : model_name(s.model)});
  long long seen = 0;
  bool known = iso_epoch(s.last_seen, &seen);
  out.push_back({"last seen", known ? age(now - seen) + " ago · " +
                                          local_hhmm(s.last_seen, tz_offset_minutes)
                                    : std::string(UNKNOWN)});
  bool main_seen = !s.model.empty();
  out.push_back({"context", main_seen ? ktokens(s.context_tokens) : std::string(UNKNOWN),
                 main_seen && context_hot(s.context_tokens)});
  out.push_back({"hooks today", duration(s.hook_ms)});
  out.push_back({"cost so far", usd(s.usd)});
  return out;
}

// A subagent's line in the detail: label, model, context, how long ago its latest request was.
struct DetailAgent {
  std::string label, model, context, seen;
  int model_colour = 5;
  bool hot = false;
};

inline std::vector<DetailAgent> detail_agents(const Session &s, long long now) {
  std::vector<DetailAgent> out;
  for (const Subagent &a : s.subagents) {
    long long at = 0;
    out.push_back({a.label, model_name(a.model), ktokens(a.tokens),
                   iso_epoch(a.at, &at) ? age(now - at) : std::string(UNKNOWN),
                   model_color(a.model), context_hot(a.tokens)});
  }
  return out;
}

// The detail's subagent list as four columns of lines (label, model, context, age), at most
// `lines` lines: when there are more, the last says how many were left off. Model and a hot
// context are recolor runs in `colours[model_colour]` and `hot`; every other text is plain.
inline void agent_list(const Session &s, long long now, const uint32_t colours[6], uint32_t hot,
                       size_t lines, std::string out[4]) {
  for (int i = 0; i < 4; i++) out[i].clear();
  auto agents = detail_agents(s, now);
  size_t total = agents.size() + s.subagents_dropped;
  if (total == 0) {
    out[0] = "none";
    return;
  }
  size_t shown = total > lines ? (lines > 0 ? lines - 1 : 0) : agents.size();
  if (shown > agents.size()) shown = agents.size();
  for (size_t i = 0; i < shown; i++) {
    const DetailAgent &a = agents[i];
    if (i) {
      for (int c = 0; c < 4; c++) out[c] += "\n";
    }
    out[0] += clip(plain_line(a.label), 38);
    out[1] += coloured(colours[a.model_colour], clip(plain_line(a.model), 16));
    out[2] += a.hot ? coloured(hot, a.context) : a.context;
    out[3] += a.seen;
  }
  if (total > shown) {
    if (shown) out[0] += "\n";
    out[0] += "+" + std::to_string(total - shown) + " more";
  }
}

// The session a detail was opened on, found again in a fresh answer by its id: its index, or -1
// when it has gone (no longer active), so the detail closes rather than show another session.
inline int find_session(const std::vector<Session> &sessions, const std::string &session_id) {
  for (size_t i = 0; i < sessions.size(); i++) {
    if (sessions[i].session_id == session_id) return (int)i;
  }
  return -1;
}

// A row's bar: its context against CONTEXT_WINDOW tokens, in its model's colour, or in warn once
// it is hot (context_hot, from 850k). No bar for the closing line or a row with no context.
static const double CONTEXT_WINDOW = 1000000;

inline Bar context_bar(const ActiveRow &r) {
  Bar b;
  if (r.more || !sane_count(r.context_tokens)) return b;
  b.seg[b.n++] = {0, unit(r.context_tokens / CONTEXT_WINDOW), r.context_hot ? BAR_WARN : BAR_MODEL};
  return b;
}

// The chart over the table, as web Today's (context_chart_view_service): a line per agent in its
// model's colour (a subagent's thinner and dashed), on a scale from 0 to a round value at or above
// the highest point and never below CONTEXT_MIN_TOP, gridlines at its top and middle, and the 85%
// warning level when the scale reaches it. A line breaks where more than CONTEXT_GAP_MINUTES pass
// between two of its points (Today's LIVE_EVERY × GAP_WINDOWS).
static const double CONTEXT_MIN_TOP = 100000;
static const double CONTEXT_WARN = 850000;
static const int CONTEXT_GAP_MINUTES = 4;

struct ContextLine {
  int colour = 5;  // the --m-N index of its agent's model
  bool main = true;
  // Its tokens at each minute, NAN where it draws nothing: a point's minute, and each minute
  // between two points no more than CONTEXT_GAP_MINUTES apart (on the straight line between them).
  std::vector<double> tokens;
};

struct ContextPlot {
  std::vector<ContextLine> lines;  // the subagents' first, so each main agent's line is over them
  double top = 0;                  // the scale's top in tokens; 0 with no line
  bool warn = false;               // the scale reaches CONTEXT_WARN
};

inline ContextPlot context_plot(const std::vector<Session> &sessions) {
  ContextPlot plot;
  std::vector<ContextLine> mains, subs;
  double peak = 0;
  for (const Session &s : sessions) {
    for (const AgentStrip &a : s.context) {
      if (a.points.empty()) continue;
      ContextLine l;
      l.main = a.main;
      // Its model as the strip sends it; else the session's (a main agent) or the subagent's of
      // that label in the answer's list; grey when none is known.
      std::string model = !a.model.empty() ? a.model : a.main ? s.model : std::string();
      if (model.empty() && !a.main) {
        for (const Subagent &sub : s.subagents) {
          if (sub.label == a.label) {
            model = sub.model;
            break;
          }
        }
      }
      l.colour = model.empty() ? 5 : model_color(model);
      l.tokens.assign(CONTEXT_MINUTES, NAN);
      int last = -1;
      double last_v = 0;
      for (const auto &p : a.points) {
        if (p.first < 0 || p.first >= CONTEXT_MINUTES || p.first <= last) continue;
        double v = (double)p.second * 1000;
        if (last >= 0 && p.first - last <= CONTEXT_GAP_MINUTES) {
          for (int m = last + 1; m < p.first; m++) {
            l.tokens[(size_t)m] = last_v + (v - last_v) * (m - last) / (p.first - last);
          }
        }
        l.tokens[(size_t)p.first] = v;
        peak = std::max(peak, v);
        last = p.first;
        last_v = v;
      }
      (a.main ? mains : subs).push_back(l);
    }
  }
  if (mains.empty() && subs.empty()) return plot;
  plot.lines = subs;
  plot.lines.insert(plot.lines.end(), mains.begin(), mains.end());
  plot.top = nice_ceiling(std::max(peak, CONTEXT_MIN_TOP));
  plot.warn = plot.top >= CONTEXT_WARN;
  return plot;
}

}  // namespace luxtokens_ui
