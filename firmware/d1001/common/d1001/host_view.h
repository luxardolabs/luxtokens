// HOSTS (page_hosts.yaml): GET /api/v1/usage/hosts as the web page's "hosts" section draws it
// (app/templates/web/partials/panel.html; dashboard_view_service host_panel, _stack, _latest,
// _latest_total, _cores, _gib, sorted_hosts): a row per host, its CPU (user, system, iowait
// stacked) and memory (used, cache stacked, swap as a line) over the span, each with its latest
// figure. Plain C++ with no LVGL, checked by tests/test_host_view.cpp; area_chart.h draws it.
#pragma once

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

#include "usage_format.h"

namespace luxtokens_ui {

// The most hosts the page has rows for, and the most buckets a band may carry (24 h of 1-minute
// buckets): an answer past that is refused before any memory is spent on it.
static const size_t HOSTS_MAX = 9;
static const size_t HOST_BUCKETS_MAX = 1440;

// One band: a percent (or null) per bucket from `start` (epoch seconds), `bucket` seconds apart.
struct HostBand {
  long long start = 0, bucket = 0;
  std::vector<double> values;  // NaN: no point in that bucket
  long long since = 0;         // the oldest a point may be and still be the band's figure now (figure_since)

  bool empty() const {
    for (double v : values) {
      if (std::isfinite(v)) return false;
    }
    return true;
  }
  // The value of the bucket holding epoch `t`, or NaN.
  double at(long long t) const {
    if (bucket <= 0 || t < start) return NAN;
    long long i = (t - start) / bucket;
    return i < (long long)values.size() ? values[(size_t)i] : NAN;
  }
  // The value at epoch `t` on straight lines between the points (each at its bucket's start), as
  // the web page's host polygons are drawn; the last point held through its bucket. A point the
  // host did not send counts as 0 beside one it did, as the web page's band adds nothing there;
  // NaN where neither neighbour has a point, or outside the buckets.
  double along(long long t) const {
    if (bucket <= 0 || t < start || values.empty()) return NAN;
    double f = (double)(t - start) / bucket;
    size_t i = (size_t)f;
    if (i >= values.size()) return NAN;
    if (i + 1 >= values.size()) return values[i];
    double a = values[i], b = values[i + 1], w = f - (double)i;
    if (!std::isfinite(a) && !std::isfinite(b)) return NAN;
    a = std::isfinite(a) ? a : 0.0;
    b = std::isfinite(b) ? b : 0.0;
    return a + (b - a) * w;
  }
  // Whether the point starting bucket `i` is joined to the next: both sent, or the last bucket's
  // held through it.
  bool joined(size_t i) const {
    if (i >= values.size() || !std::isfinite(values[i])) return false;
    return i + 1 == values.size() || std::isfinite(values[i + 1]);
  }
};

struct Host {
  std::string host;
  // False once it has sent nothing for 15 minutes (docs/API.md): its latest figures are old.
  bool reporting = true;
  double cores = NAN, mem_used_bytes = NAN, mem_total_bytes = NAN;
  HostBand cpu[3];  // user, system, iowait
  HostBand mem[2];  // used, cache
  HostBand swap;
};

struct HostsRead {
  std::vector<Host> hosts;
  size_t dropped = 0;  // hosts past HOSTS_MAX the answer also had
  std::string span = "6h";        // the span the answer is for
  std::string asked_span = "6h";  // the span the page's buttons chose (the next read asks for it)
  std::string sort = "name";      // name, cpu or mem, as the web page's sort buttons
  std::vector<std::string> hidden;  // host short names whose charts are hidden (the host buttons)
  bool loading = false;           // a span button asked for another span that has not answered
  std::string read_at;
  bool stale = false;
};

// The web page's span and sort buttons, in its order.
static const char *const HOST_SPANS[5] = {"1h", "3h", "6h", "12h", "24h"};
static const char *const HOST_SORTS[3] = {"name", "cpu", "mem"};

inline std::string host_span(const std::string &span) {
  for (const char *s : HOST_SPANS) {
    if (span == s) return span;
  }
  return "6h";
}

inline std::string host_sort(const std::string &sort) {
  for (const char *s : HOST_SORTS) {
    if (sort == s) return sort;
  }
  return "name";
}

inline HostsRead &hosts_read() {
  static HostsRead r;
  return r;
}

// A tap on a span button: the next read asks for it. Until it answers, the charts stay on the span
// they were drawn for, and the page marks the asked span as being read.
inline void hosts_pick_span(const std::string &span) {
  HostsRead &r = hosts_read();
  r.asked_span = host_span(span);
  r.loading = r.asked_span != r.span;
}

// A span the server knows, in seconds (docs/API.md: 1h, 3h, 6h, 12h, 24h); 6 h otherwise.
inline long long span_seconds(const std::string &span) {
  if (span == "1h") return 3600;
  if (span == "3h") return 3 * 3600;
  if (span == "12h") return 12 * 3600;
  if (span == "24h") return 24 * 3600;
  return 6 * 3600;
}

// The oldest a point may be and still say how a host is at `read_at` (epoch), as the web page's
// fresh_since: 15 minutes, or one bucket of the span where that is longer (20 minutes at 24h).
static const long long HOST_NOW_S = 900;

inline long long figure_since(long long read_at, long long bucket) { return read_at - std::max(HOST_NOW_S, bucket); }

// The latest point of one band, NaN when the host sent none, or none since the band's `since`: a
// measure that stopped while the host's others go on has no figure now.
inline double latest_value(const HostBand &b) {
  for (size_t i = b.values.size(); i-- > 0;) {
    if (std::isfinite(b.values[i])) return b.start + (long long)i * b.bucket >= b.since ? b.values[i] : NAN;
  }
  return NAN;
}

// ... as a whole percent, as the web page's _latest; – when there is none.
inline std::string latest_pct(const HostBand &b) {
  double v = latest_value(b);
  return std::isfinite(v) ? pct0(v) : UNKNOWN;
}

// The bands' sum at their latest time (CPU busy: user + system + iowait), as _latest_sum; NaN
// when the host sent none, or none since the bands' `since`.
inline double latest_sum(const HostBand *bands, int n) {
  long long last = 0, since = 0;
  bool any = false;
  for (int b = 0; b < n; b++) {
    since = std::max(since, bands[b].since);
    for (size_t i = 0; i < bands[b].values.size(); i++) {
      if (!std::isfinite(bands[b].values[i])) continue;
      long long t = bands[b].start + (long long)i * bands[b].bucket;
      if (!any || t > last) last = t;
      any = true;
    }
  }
  if (!any || last < since) return NAN;
  double sum = 0;
  for (int b = 0; b < n; b++) {
    double v = bands[b].at(last);
    // Only a point at exactly that time counts, as the web page's p.at == last.
    if (std::isfinite(v) && bands[b].bucket > 0 && (last - bands[b].start) % bands[b].bucket == 0) sum += v;
  }
  return sum;
}

inline std::string latest_total(const HostBand *bands, int n) {
  double total = latest_sum(bands, n);
  return std::isfinite(total) ? pct0(total) : UNKNOWN;
}

// A row's figures, as the web page's host_panel: CPU busy, memory used, and swap (empty when the
// host sent none). A host that is not reporting is off, and has no swap figure.
static const char *const HOST_OFF = "off";

inline std::string cpu_figure(const Host &h) { return h.reporting ? latest_total(h.cpu, 3) : HOST_OFF; }

inline std::string mem_figure(const Host &h) { return h.reporting ? latest_pct(h.mem[0]) : HOST_OFF; }

inline std::string swap_figure(const Host &h) {
  return h.reporting && !h.swap.empty() ? latest_pct(h.swap) : "";
}

// "of 32 cores", or empty when the host did not report its core count, as _cores.
inline std::string cores_label(double cores) {
  if (!std::isfinite(cores) || cores == 0) return "";
  return "of " + fmt("%.0f", cores) + " cores";
}

// "38.2 / 125 GiB", or empty when the host did not report both sizes, as _gib.
inline std::string gib_label(double used, double total) {
  if (!std::isfinite(used) || !std::isfinite(total) || total == 0) return "";
  const double gib = 1024.0 * 1024.0 * 1024.0;
  return fmt("%.1f", used / gib) + " / " + fmt("%.0f", total / gib) + " GiB";
}

// A host name's natural order, as _name_key: its digit runs compare as numbers (host9 before host10).
inline bool name_before(const std::string &a, const std::string &b) {
  size_t i = 0, j = 0;
  while (i < a.size() && j < b.size()) {
    bool da = isdigit((unsigned char)a[i]), db = isdigit((unsigned char)b[j]);
    size_t ie = i, je = j;
    while (ie < a.size() && (bool)isdigit((unsigned char)a[ie]) == da) ie++;
    while (je < b.size() && (bool)isdigit((unsigned char)b[je]) == db) je++;
    std::string pa = a.substr(i, ie - i), pb = b.substr(j, je - j);
    if (da != db) return da;  // a number sorts before text, as (0, int) before (1, str)
    if (da) {
      // Compare as numbers: strip leading zeros, then by length, then digits.
      size_t za = pa.find_first_not_of('0'), zb = pb.find_first_not_of('0');
      std::string na = za == std::string::npos ? "0" : pa.substr(za), nb = zb == std::string::npos ? "0" : pb.substr(zb);
      if (na.size() != nb.size()) return na.size() < nb.size();
      if (na != nb) return na < nb;
    } else if (pa != pb) {
      return pa < pb;
    }
    i = ie;
    j = je;
  }
  return a.size() - i < b.size() - j;
}

inline void sort_by_name(std::vector<Host> &hosts) {
  std::stable_sort(hosts.begin(), hosts.end(), [](const Host &x, const Host &y) { return name_before(x.host, y.host); });
}

// The hosts in `sort`'s order, as the web page's sorted_hosts: by name, or the busiest first by
// the latest CPU busy (user + system + iowait) or memory used, a host that is not reporting or
// sent nothing last, ties by name.
inline void sort_hosts(std::vector<Host> &hosts, const std::string &sort) {
  sort_by_name(hosts);
  if (sort != "cpu" && sort != "mem") return;
  auto use = [&](const Host &h) -> double {
    if (!h.reporting) return NAN;
    return sort == "cpu" ? latest_sum(h.cpu, 3) : latest_value(h.mem[0]);
  };
  std::stable_sort(hosts.begin(), hosts.end(), [&](const Host &x, const Host &y) {
    double a = use(x), b = use(y);
    bool na = !std::isfinite(a), nb = !std::isfinite(b);
    if (na != nb) return nb;  // a host with figures before one without
    return !na && a > b;
  });
}

// Every host's short name in name order: the show/hide buttons, which never reorder.
inline std::vector<std::string> host_names(std::vector<Host> hosts) {
  sort_by_name(hosts);
  std::vector<std::string> out;
  for (const Host &h : hosts) out.push_back(host_short(h.host));
  return out;
}

inline bool is_hidden(const std::vector<std::string> &hidden, const std::string &name) {
  return std::find(hidden.begin(), hidden.end(), name) != hidden.end();
}

// The host buttons' fit in `room` px, a name `widths[i]` px wide in each: the padding either side
// of every name, HOST_BUTTON_PAD where they fit and as little as HOST_BUTTON_PAD_MIN, then the
// widest a name may be (a longer one ends in "...").
static const int HOST_BUTTON_GAP = 6;
static const int HOST_BUTTON_BORDER = 2;
static const int HOST_BUTTON_PAD = 12;
static const int HOST_BUTTON_PAD_MIN = 4;

struct HostButtonFit {
  int pad, name_max;
};

inline HostButtonFit host_button_fit(const std::vector<int> &widths, int room) {
  int n = (int)widths.size(), widest = 0, names = 0;
  if (n == 0) return {HOST_BUTTON_PAD, 0};
  for (int w : widths) {
    widest = std::max(widest, w);
    names += w;
  }
  room -= (n - 1) * HOST_BUTTON_GAP + 2 * n * HOST_BUTTON_BORDER;
  int pad = room > names ? (room - names) / (2 * n) : 0;
  if (pad >= HOST_BUTTON_PAD_MIN) return {std::min(pad, HOST_BUTTON_PAD), widest};
  room -= 2 * n * HOST_BUTTON_PAD_MIN;
  int most = widest;
  while (most > 0) {
    int used = 0;
    for (int w : widths) used += std::min(w, most);
    if (used <= room) break;
    most--;
  }
  return {HOST_BUTTON_PAD_MIN, most};
}

// A tap on a host's button: hide it, or show it again.
inline void toggle_hidden(std::vector<std::string> &hidden, const std::string &name) {
  auto at = std::find(hidden.begin(), hidden.end(), name);
  if (at == hidden.end()) hidden.push_back(name);
  else hidden.erase(at);
}

// The hidden hosts as kept in flash ("host10,host20") and back; empty names and repeats are dropped. A
// host name is anyone's to choose: a comma or backslash in one is escaped with a backslash.
inline std::string hidden_csv(const std::vector<std::string> &hidden) {
  std::string out;
  for (const std::string &h : hidden) {
    if (!out.empty()) out += ',';
    for (char c : h) {
      if (c == ',' || c == '\\') out += '\\';
      out += c;
    }
  }
  return out;
}

inline std::vector<std::string> hidden_from_csv(const std::string &csv) {
  std::vector<std::string> out;
  std::string name;
  auto take = [&]() {
    if (!name.empty() && !is_hidden(out, name)) out.push_back(name);
    name.clear();
  };
  for (size_t i = 0; i < csv.size(); i++) {
    if (csv[i] == '\\' && i + 1 < csv.size()) name += csv[++i];
    else if (csv[i] == ',') take();
    else name += csv[i];
  }
  take();
  return out;
}

// The stacked tops of `n` bands across a chart `width` px wide and `height` px tall over the span
// ending at `end`: tops[b][x] is band b's top in px from the bottom, as the web page's _stack (a
// band with no point at a time adds nothing there; each value held to 0-100, the sum to the
// chart). Between two buckets the chart is blank unless the bands have a point at both, as the web
// page's _runs cuts it: the time a host was off.
//
// Sub-column x is at the whole second x * span / width into the span. Each value is
// HostBand::along's, in floats: this runs for every sub-column of every band of every chart (some
// 13,000 a host), and the device does single-precision floats in its FPU but doubles in software.
// A top lands within one step of along's (tests/test_host_view.cpp).
inline std::vector<std::vector<int>> host_tops(const HostBand *bands, int n, long long end, long long span,
                                               int width, int height) {
  std::vector<std::vector<int>> tops(n, std::vector<int>(width > 0 ? width : 0, 0));
  if (width <= 0 || height <= 2 || span <= 0 || n <= 0) return tops;
  static std::vector<std::vector<float>> values;  // each band's values, as floats
  if (values.size() < (size_t)n) values.resize((size_t)n);
  for (int b = 0; b < n; b++) values[b].assign(bands[b].values.begin(), bands[b].values.end());
  const float scale = (float)(height - 2) / 100.0f;
  for (int x = 0; x < width; x++) {
    const long long t = end - span + (long long)x * span / width;
    float below = 0.0f;
    bool from = false, to = false;  // some band has a point at the bucket before, and after
    for (int b = 0; b < n; b++) {
      const HostBand &band = bands[b];
      const std::vector<float> &vals = values[b];
      float v = 0.0f;  // no point: adds nothing
      if (band.bucket > 0 && band.bucket <= INT32_MAX && t >= band.start && !vals.empty()) {
        // Seconds into the band, through 32 bits (a 64-bit integer's float is software too);
        // past INT32_MAX it is past any bucket a band holds.
        const long long into = std::min<long long>(t - band.start, INT32_MAX);
        const float f = (float)(int32_t)into / (float)(int32_t)band.bucket;
        const size_t i = (size_t)f;
        if (i + 1 < vals.size()) {
          float lo = vals[i], hi = vals[i + 1];
          from = from || std::isfinite(lo);
          to = to || std::isfinite(hi);
          if (std::isfinite(lo) || std::isfinite(hi)) {
            lo = std::isfinite(lo) ? lo : 0.0f;
            hi = std::isfinite(hi) ? hi : 0.0f;
            v = lo + (hi - lo) * (f - (float)i);
          }
        } else if (i < vals.size()) {
          v = vals[i];
          if (std::isfinite(v)) from = to = true;
        }
      }
      v = std::isfinite(v) ? std::min(std::max(v, 0.0f), 100.0f) : 0.0f;
      below = std::min(below + v, 100.0f);
      tops[b][x] = (int)(below * scale + 0.5f);  // rounded: `below` is never negative
    }
    if (!from || !to) {
      for (int b = 0; b < n; b++) tops[b][x] = 0;
    }
  }
  return tops;
}

// The swap line's height in px from the bottom at each x, -1 where the host sent no point: a line
// runs only between two points it sent, as the web page's _percent_lines.
inline std::vector<int> host_line(const HostBand &band, long long end, long long span, int width, int height) {
  std::vector<int> ys(width > 0 ? width : 0, -1);
  if (width <= 0 || height <= 2 || span <= 0) return ys;
  for (int x = 0; x < width; x++) {
    long long t = end - span + (long long)((double)x / width * span);
    if (band.bucket <= 0 || t < band.start || !band.joined((size_t)((t - band.start) / band.bucket))) continue;
    double v = band.along(t);
    if (std::isfinite(v)) ys[x] = (int)std::lround(std::min(std::max(v, 0.0), 100.0) / 100.0 * (height - 2));
  }
  return ys;
}

// HOSTS' rows share the screen from `top` to `bottom`: `rows` rows (the hosts shown, and the "+N
// more" line), each a `label_h` line of figures over its charts, the charts as tall as the row's
// share leaves (8 px between rows), at least HOST_CHART_MIN_H and at most `most`.
static const int HOST_CHART_MIN_H = 30;
static const int HOST_CHART_MAX_H = 120;

struct HostRowLayout {
  int top, pitch, chart_h;
};

inline HostRowLayout host_row_layout(size_t rows, int top, int bottom, int label_h, int most) {
  int n = rows > 0 ? (int)rows : 1;
  int pitch = (bottom - top) / n;
  int chart = pitch - label_h - 8;
  chart = chart < HOST_CHART_MIN_H ? HOST_CHART_MIN_H : chart > most ? most : chart;
  if (pitch < label_h + chart + 8) pitch = label_h + chart + 8;
  return {top, pitch, chart};
}

// HOSTS' columns across a row `width` wide: the names as wide as the longest shown (`name_w`, at
// least HOST_NAME_MIN_W), then the CPU and the memory charts sharing the rest, HOST_NAME_GAP after
// the names and HOST_CHART_GAP between the charts. A chart is at most HOST_CHART_MAX_W; a row it
// leaves short ends there.
static const int HOST_NAME_MIN_W = 24;
static const int HOST_NAME_GAP = 12;
static const int HOST_CHART_GAP = 24;
static const int HOST_CHART_MAX_W = 600;

struct HostColumns {
  int name_w, cpu_x, mem_x, chart_w;
};

inline HostColumns host_columns(int name_w, int width) {
  if (name_w < HOST_NAME_MIN_W) name_w = HOST_NAME_MIN_W;
  int chart = (width - name_w - HOST_NAME_GAP - HOST_CHART_GAP) / 2;
  if (chart > HOST_CHART_MAX_W) chart = HOST_CHART_MAX_W;
  if (chart < 0) chart = 0;
  // A name too long for the charts to keep their least: the name gives way (it ends in "...").
  int least = width / 3;
  if (chart < least) {
    chart = least;
    name_w = width - 2 * chart - HOST_NAME_GAP - HOST_CHART_GAP;
  }
  int cpu_x = name_w + HOST_NAME_GAP;
  return {name_w, cpu_x, cpu_x + chart + HOST_CHART_GAP, chart};
}

}  // namespace luxtokens_ui
