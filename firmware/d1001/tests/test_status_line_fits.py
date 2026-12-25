"""status_line.h pill: every line the firmware words for the footer fits its pill (web_top.yaml:
max_width less its padding, Inter Medium at the pill's size), so what matters in it is never cut to
"...". Run with `make unit`, from firmware/d1001."""

import os
import re
import subprocess
import sys
import tempfile

import freetype

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = open(os.path.join(HERE, "..", "common", "d1001", "web_top.yaml"), encoding="utf-8").read()
PX = 24
CASES = [
    ("ota_paused", "downloads failed, next try at 12:58 PM"),
    ("firmware_download_failed", "read at 131072 of 4935836 bytes: ESP_FAIL"),
    ("ota_md5_mismatch", ""),
    ("ota_low_battery", "3.41V"),
    ("ota_rolled_back", "2026.12.27+94d910c was rolled back"),
    ("ota_refused", "firmware not on the server's host"),
    ("ota_radio_failed", "WiFi radio not written"),
    *(
        (code, detail)
        for code in ("register_failed", "config_fetch_failed", "settings_save_failed", "usage_fetch_failed")
        for detail in ("HTTP 502", "HTTP 404", "connection error", "dns error", "timed out", "unreadable answer", "short answer", "HTTP 200", "reads queued past the limit")
    ),
]


def pills(cases):
    """Each case's pill, from status_line.h itself."""
    calls = "".join(f'puts(luxwx_status::pill("{c}", "{d}").c_str());' for c, d in cases)
    with tempfile.TemporaryDirectory() as tmp:
        src, out = os.path.join(tmp, "t.cpp"), os.path.join(tmp, "t")
        with open(src, "w", encoding="utf-8") as f:
            f.write(f'#include <cstdio>\n#include "{HERE}/../common/d1001/status_line.h"\nint main() {{ {calls} }}\n')
        subprocess.run(["g++", "-std=c++17", "-o", out, src], check=True)
        return subprocess.run([out], check=True, capture_output=True, text=True).stdout.splitlines()


def width(face, text):
    total = 0.0
    for c in text:
        face.load_char(c)
        total += face.glyph.metrics.horiAdvance / 64
    return total


pill = re.search(r"max_width: (\d+)", TOP)
pads = [int(n) for n in re.findall(r"pad_(?:left|right): (\d+)", TOP[pill.start() - 600 : pill.end() + 600])] if pill else []
room = int(pill.group(1)) - 2 * max(pads, default=12) if pill else 0
face = freetype.Face(os.path.join(HERE, "..", "fonts", "Inter", "Inter-Medium.ttf"))
face.set_pixel_sizes(0, PX)
failures = 0
if room != 396:
    print(f"FAIL the pill holds {room} px, not the 396 status_line.h names")
    failures += 1
if width(face, "Retrying: update (downloads failed, next try at 9:21 PM)") <= room:
    print("FAIL control: a line too long measures as fitting")
    failures += 1
for (code, detail), text in zip(CASES, pills(CASES), strict=True):
    if width(face, text) > room:
        print(f"FAIL {code} '{detail}': '{text}' is {width(face, text):.0f} px of {room}")
        failures += 1
if failures == 0:
    print("status_line_fits: all passed")
sys.exit(1 if failures else 0)
