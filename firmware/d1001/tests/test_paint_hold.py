"""Every paint script times itself for telemetry (`PaintHold`, page_frames.h): a paint runs on the
loop, and one that is not timed holds touch and drawing with nothing to show for it. Read for each
paint_<name>.yaml: the hold comes before any work, so only the `using` line, the check that the
script's own screen is the one shown, and comments may stand above it. Run with `make unit`, from
firmware/d1001 (or pass another directory of scripts)."""

import re
import sys
from pathlib import Path

SCRIPTS = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "common/d1001"
HOLD = "PaintHold hold(id(active_screen), millis);"
ABOVE = re.compile(r"using namespace luxtokens_ui;|int screen = id\(active_screen\);|if \(.*\) return;|//.*|")

bad, scripts = [], sorted(SCRIPTS.glob("paint_*.yaml"))
for script in scripts:
    body = script.read_text(encoding="utf-8").split("- lambda: |-\n", 1)[-1].splitlines()
    for line in (text.strip() for text in body):
        if line == HOLD:
            break
        if not ABOVE.fullmatch(line):
            bad.append(f"{script.name}: '{line}' runs before the paint is timed")
            break
    else:
        bad.append(f"{script.name}: the paint is not timed")
for place in bad:
    print(f"FAIL {place} ({HOLD})")
if not scripts:
    print("FAIL no paint script found: this test reads nothing")
if bad or not scripts:
    sys.exit(1)
print(f"test_paint_hold: ok ({len(scripts)} paint scripts)")
