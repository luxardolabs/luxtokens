"""d1001.yaml: LVGL's draw buffer stays out of internal RAM while malloc and new can use only
internal RAM. ESPHome allocates a buffer of a quarter of the screen or less in internal RAM, and
with CONFIG_SPIRAM_USE_MALLOC off that is the RAM TLS and every usage answer are read into: a
250 KB buffer there leaves too little and the display restarts. TLS, whose own setting keeps it in
internal RAM, is set to use PSRAM. Run with `make unit`, from
firmware/d1001."""

import os
import re
import sys

_YAML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "d1001.yaml")


def block(text, key):
    """The lines of a top-level YAML key's block, comments dropped."""
    out, inside = [], False
    for line in text.splitlines():
        if re.match(r"^\S", line):
            inside = line.startswith(key + ":")
            continue
        if inside:
            out.append(line.split("#", 1)[0])
    return "\n".join(out)


def buffer_percent(lvgl):
    """lvgl: buffer_size as a percentage, 100 when unset (ESPHome's default, the full screen)."""
    m = re.search(r"^\s+buffer_size:\s*([0-9.]+)\s*(%?)\s*$", lvgl, re.M)
    if not m:
        return 100.0
    value = float(m.group(1))
    return value if m.group(2) else value * 100


def malloc_uses_psram(esp32):
    return re.search(r"CONFIG_SPIRAM_USE_MALLOC:\s*[\"']?y", esp32) is not None


def tls_uses_psram(esp32):
    return re.search(r"CONFIG_MBEDTLS_(EXTERNAL|DEFAULT)_MEM_ALLOC:\s*[\"']?y", esp32) is not None


text = open(_YAML, encoding="utf-8").read()
percent = buffer_percent(block(text, "lvgl"))
failures = 0
if percent <= 25 and not malloc_uses_psram(block(text, "esp32")):
    print(f"FAIL lvgl buffer_size {percent:g}% goes in internal RAM, the only RAM malloc uses here")
    failures += 1

# ESP-IDF's default keeps every TLS buffer in internal RAM, 16 KB in one piece for each connection.
if not tls_uses_psram(block(text, "esp32")):
    print("FAIL TLS takes its buffers from internal RAM, which a firmware download can run out of")
    failures += 1

# The parsers themselves, on the shapes they must read.
if buffer_percent("  buffer_size: 12.5%\n") != 12.5 or buffer_percent("  buffer_size: 0.25\n") != 25:
    print("FAIL buffer_percent misreads a percentage or a fraction")
    failures += 1
if buffer_percent("  draw_rounding: 2\n") != 100:
    print("FAIL buffer_percent: an unset buffer_size is the full screen")
    failures += 1

if failures == 0:
    print("memory_config: all passed")
sys.exit(1 if failures else 0)
