"""The host bench, read as the device: the PC simulator draws many times faster than the P4, so
its times are scaled by what the device itself measured (telemetry's page_frames, page_frames.h).

  calibrate: the bench log of a released commit (make host-bench run on it) and the page_frames the
             device sent on that release -> bench/device.json, each screen's device/simulator ratio
             for a full draw and for an animation frame.
  estimate:  a bench log (make host-bench on the working tree) and bench/device.json -> each
             screen's estimated device first frame, frame time and fps.

A screen the device has not measured is estimated with the median ratio of those it has. The
ratios carry the pages' order and a change's share, not exact device times: shadows, blends and
PSRAM-bound work scale differently from plain fills. Checked by tests/test_bench_device.py.
"""

import argparse
import json
import re
import statistics
import sys

ENTRY = re.compile(
    r"glow on: screen (\d+): entry (\d+) ms, (\d+) frames \(\d+ fps\), longest (\d+) ms, drawing (\d+) ms"
)
REDRAW = re.compile(r"glow on: screen (\d+): redraw median (\d+) us")
# Below this the animation reads as stutter, not motion.
SMOOTH_FPS = 30


def frame_ms(frames, drawing, longest=None):
    """One animation frame's drawing time: the entry window's drawing over its frames, the first
    full draw left out when it falls inside (`longest`, from a build that did not draw the page
    before its animations)."""
    if longest is not None and frames > 1:
        return (drawing - longest) / (frames - 1)
    return drawing / frames if frames else 0.0


def read_bench(text):
    """{screen: {"redraw_ms", "frame_ms"}} from a bench log (the glow-on lines)."""
    out = {}
    for m in ENTRY.finditer(text):
        s, _, frames, _, drawing = (int(g) for g in m.groups())
        out.setdefault(s, {})["frame_ms"] = frame_ms(frames, drawing)
    for m in REDRAW.finditer(text):
        out.setdefault(int(m.group(1)), {})["redraw_ms"] = int(m.group(2)) / 1000.0
    return {s: v for s, v in out.items() if "frame_ms" in v and "redraw_ms" in v}


def read_device(entries):
    """{screen: {"first_ms", "frame_ms"}} from page_frames entries. An entry without first_ms (a
    build that logged none) takes its longest frame as the first full draw, and leaves it out of
    the frame time."""
    out = {}
    for e in entries:
        if not e.get("frames"):
            continue
        first = e.get("first_ms")
        if first:
            per = frame_ms(e["frames"], e["drawing_ms"])
        else:
            first = e["longest_ms"]
            per = frame_ms(e["frames"], e["drawing_ms"], e["longest_ms"])
        out[int(e["screen"])] = {"first_ms": first, "frame_ms": per}
    return out


def device_entries(report, firmware):
    """The page_frames entries in `report`: `make device-frames`' JSON, a list of displays each with
    its `screens`, of which the display on `firmware` that measured the most screens; or the bare
    entries themselves."""
    if not any("screens" in d for d in report):
        return report
    on_it = [d["screens"] for d in report if d.get("firmware_version") == firmware]
    if not on_it:
        seen = sorted({str(d.get("firmware_version")) for d in report})
        raise ValueError(f"no display in the report is on {firmware} (it has {', '.join(seen)})")
    return max(on_it, key=lambda screens: len(read_device(screens)))


def calibrate(bench_text, device_entries, firmware):
    sim = read_bench(bench_text)
    dev = read_device(device_entries)
    screens = {}
    for s in sorted(set(sim) & set(dev)):
        if sim[s]["redraw_ms"] <= 0 or sim[s]["frame_ms"] <= 0:
            continue
        screens[str(s)] = {
            "full": round(dev[s]["first_ms"] / sim[s]["redraw_ms"], 2),
            "frame": round(dev[s]["frame_ms"] / sim[s]["frame_ms"], 2),
            "device_first_ms": round(dev[s]["first_ms"], 1),
            "device_frame_ms": round(dev[s]["frame_ms"], 1),
        }
    if not screens:
        raise ValueError("no screen is in both the bench log and the device's page_frames")
    return {"firmware": firmware, "screens": screens}


def estimate(bench_text, calibration):
    sim = read_bench(bench_text)
    cal = calibration["screens"]
    full_med = statistics.median(c["full"] for c in cal.values())
    frame_med = statistics.median(c["frame"] for c in cal.values())
    rows = []
    for s in sorted(sim):
        c = cal.get(str(s))
        full = c["full"] if c else full_med
        frame = c["frame"] if c else frame_med
        first = sim[s]["redraw_ms"] * full
        per = sim[s]["frame_ms"] * frame
        fps = 1000.0 / per if per > 0 else 0.0
        rows.append({"screen": s, "first_ms": first, "frame_ms": per, "fps": fps, "measured": c is not None})
    return rows


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("calibrate")
    c.add_argument("--bench", required=True, help="bench log of the released commit")
    c.add_argument("--device", required=True, help="make device-frames' JSON, or its bare page_frames entries")
    c.add_argument("--firmware", required=True, help="the release's firmware build")
    c.add_argument("--out", required=True)
    e = sub.add_parser("estimate")
    e.add_argument("--bench", required=True)
    e.add_argument("--calibration", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "calibrate":
        with open(a.bench) as b, open(a.device) as d:
            try:
                cal = calibrate(b.read(), device_entries(json.load(d), a.firmware), a.firmware)
            except ValueError as err:
                print(f"REFUSING: {err}")
                return 1
        with open(a.out, "w") as o:
            json.dump(cal, o, indent=2)
            o.write("\n")
        print(f"calibrated {len(cal['screens'])} screens against {a.firmware}")
        return 0
    with open(a.bench) as b, open(a.calibration) as f:
        cal = json.load(f)
        rows = estimate(b.read(), cal)
    print(f"device estimate (calibrated against {cal['firmware']}):")
    slow = 0
    for r in rows:
        flag = "" if r["fps"] >= SMOOTH_FPS else f"  < {SMOOTH_FPS} fps"
        slow += 1 if flag else 0
        note = "" if r["measured"] else "  (median ratio)"
        print(
            f"  screen {r['screen']}: first frame {r['first_ms']:.0f} ms, "
            f"animation frame {r['frame_ms']:.1f} ms ({r['fps']:.0f} fps){flag}{note}"
        )
    print(f"{slow} screen(s) below {SMOOTH_FPS} fps")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
