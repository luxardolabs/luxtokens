"""Every page's top bar is filled in: each page that includes a top bar (web_top.yaml or
chrome_header.yaml) has its row in refresh_chrome.yaml's table, which sets the WiFi and battery
glyphs, the clock and the error pill of the page on screen. A page with no row shows none of them.
Run with `make unit`, from firmware/d1001."""

import glob
import os
import re
import sys

_COMMON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "common", "d1001")


def read(path):
    with open(path, encoding="utf-8") as f:
        return "\n".join(line.split("#", 1)[0] for line in f)


bars = {}
for path in sorted(glob.glob(os.path.join(_COMMON, "page_*.yaml"))):
    found = re.search(r"file:\s*(?:web_top|chrome_header)\.yaml,\s*vars:\s*\{\s*prefix:\s*(\w+)", read(path))
    if found:
        bars[os.path.basename(path)] = found.group(1)

rows = set(re.findall(r"\{\s*\d+,\s*id\((\w+?)_wifi(?:_lbl)?\)", read(os.path.join(_COMMON, "refresh_chrome.yaml"))))

failures = [f"{page}: no row for {prefix}_wifi in refresh_chrome.yaml" for page, prefix in bars.items() if prefix not in rows]
if len(bars) < 20:
    failures.append(f"only {len(bars)} pages with a top bar found: the test no longer reads them")

for f in failures:
    print("FAIL test_chrome_pages:", f)
if failures:
    sys.exit(1)
print(f"test_chrome_pages: {len(bars)} pages, all passed")
