"""tooling/bench_device.py: the host bench scaled by what the device measured. Run with `make unit`,
from firmware/d1001."""

import importlib.util
import json
import os
import sys
import tempfile

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tooling", "bench_device.py")
_SPEC = importlib.util.spec_from_file_location("bench_device", _PATH)
bd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bd)

failures = 0


def expect(ok, what):
    global failures
    if not ok:
        print(f"FAIL {what}")
        failures += 1


BENCH = """glow on: screen 20: entry 2800 ms, 150 frames (54 fps), longest 8 ms, drawing 300 ms
glow on: screen 20: redraw median 6000 us, longest 7000 us (5 redraws)
glow 0: screen 20: entry 2800 ms, 150 frames (54 fps), longest 8 ms, drawing 999 ms
glow 0: screen 20: redraw median 9999 us, longest 9999 us (5 redraws)
glow on: screen 13: entry 732 ms, 40 frames (55 fps), longest 4 ms, drawing 80 ms
glow on: screen 13: redraw median 5000 us, longest 6000 us (5 redraws)
glow on: screen 12: entry 600 ms, 30 frames (50 fps), longest 5 ms, drawing 60 ms
glow on: screen 12: redraw median 4000 us, longest 5000 us (5 redraws)
"""

# The device's own numbers: 20 from a build that logged no first frame (its longest is the first
# full draw, inside the window), 13 with first_ms.
DEVICE = [
    {"screen": 20, "page": "trends", "entry_ms": 2800, "frames": 65, "longest_ms": 170, "drawing_ms": 2730},
    {"screen": 13, "page": "sessions", "first_ms": 150, "entry_ms": 732, "frames": 20, "longest_ms": 50,
     "drawing_ms": 800},
    {"screen": 15, "page": "today", "first_ms": 140},  # no entry window yet: skipped
]

sim = bd.read_bench(BENCH)
expect(sim[20]["redraw_ms"] == 6.0 and sim[20]["frame_ms"] == 2.0, "glow-on lines only")

dev = bd.read_device(DEVICE)
expect(dev[20] == {"first_ms": 170, "frame_ms": 40.0}, "no first_ms: longest is the first draw, left out of frames")
expect(dev[13] == {"first_ms": 150, "frame_ms": 40.0}, "first_ms given: every frame counts")
expect(15 not in dev, "a screen with no entry window is skipped")

cal = bd.calibrate(BENCH, DEVICE, "2026.12.12+3bbe664")
expect(cal["screens"]["20"]["full"] == round(170 / 6.0, 2), "full-draw ratio")
expect(cal["screens"]["20"]["frame"] == 20.0, "frame ratio")
expect(cal["screens"]["13"]["frame"] == 20.0, "13's frame ratio")
expect("12" not in cal["screens"], "a screen the device did not measure has no ratio")

rows = {r["screen"]: r for r in bd.estimate(BENCH, cal)}
expect(abs(rows[20]["frame_ms"] - 40.0) < 1e-9 and abs(rows[20]["fps"] - 25.0) < 1e-9, "the released build estimates itself")
expect(not rows[12]["measured"] and abs(rows[12]["frame_ms"] - 2.0 * 20.0) < 1e-9, "unmeasured: median ratio")

try:
    bd.calibrate(BENCH, [], "x")
    expect(False, "nothing in common is an error")
except ValueError:
    pass

# What `make device-frames` prints: a list of displays, each with its screens.
REPORT = [
    {"id": "a", "name": "Old", "firmware_version": "2026.12.11+aaaaaaa", "screens": DEVICE[:1]},
    {"id": "b", "name": "New", "firmware_version": "2026.12.12+3bbe664", "screens": DEVICE[2:]},
    {"id": "c", "name": "Desk", "firmware_version": "2026.12.12+3bbe664", "screens": DEVICE},
]
expect(bd.device_entries(REPORT, "2026.12.12+3bbe664") == DEVICE, "the display on that build with the most measured")
expect(bd.device_entries(DEVICE, "x") == DEVICE, "bare entries are taken as they are")
try:
    bd.device_entries(REPORT, "2026.12.13+bbbbbbb")
    expect(False, "a build no display runs is an error")
except ValueError as e:
    expect("2026.12.12+3bbe664" in str(e), "... that names the builds there are")
with tempfile.TemporaryDirectory() as d:
    for name, text in (("bench.log", BENCH), ("device.json", json.dumps(REPORT))):
        with open(os.path.join(d, name), "w") as f:
            f.write(text)
    out = os.path.join(d, "out.json")
    args = ["calibrate", "--bench", os.path.join(d, "bench.log"), "--device", os.path.join(d, "device.json"), "--out", out]
    expect(bd.main([*args, "--firmware", "2026.12.12+3bbe664"]) == 0, "calibrate takes the report")
    with open(out) as f:
        expect(json.load(f) == cal, "... to the same calibration as the bare entries")
    expect(bd.main([*args, "--firmware", "none"]) == 1, "... and refuses a build no display runs")

if failures == 0:
    print("bench_device: all passed")
sys.exit(1 if failures else 0)
