#!/bin/bash
# The night clock and the tap that opens the pages over it: rotation_tick.yaml's own lines and the
# touch handler of rotation_start.yaml, cut from their YAML and run on a clock of the test's own over
# stand-ins for the panel (scenarios.cpp). Part of `make unit`, in the simulator image.
# Usage, from firmware/d1001: tests/night_clock/run.sh <ArduinoJson src>
set -eu
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
cut() { python3 -I tests/yaml_lambda.py "$@"; }
d=common/d1001
cut block $d/rotation_tick.yaml 'int screen = id(active_screen);' > "$out/tick.inc"
cut range $d/rotation_start.yaml 'static lv_point_t down = ' 'id(rotation_show).execute((int)slot_after(rot, delta));' > "$out/touch.inc"
echo '};' >> "$out/touch.inc"
cut range $d/settings_fill.yaml 's.night_now = ' 's.night_now = ' > "$out/slider.inc"
cut range $d/modal_settings.yaml 's.night_now = ' 's.night_now = ' > "$out/slider_let_go.inc"
g++ -std=c++17 -w -I"$out" -I. -Itests/state_machine/inc -isystem "$1" -o "$out/t" tests/night_clock/scenarios.cpp
"$out/t"
