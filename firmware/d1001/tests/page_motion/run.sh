#!/bin/bash
# What a page, or a split of TODAY BY, does between its paint and its motion: breakdown_go.yaml's and
# page_settle.yaml's own lines, entry_log.yaml's, rotation_read.yaml's and usage_deliver's gate in base-d1001.yaml, cut from their YAML and run
# over stand-ins (scenarios.cpp). Part of `make unit`, in the simulator image.
# Usage, from firmware/d1001: tests/page_motion/run.sh <ArduinoJson src>
set -eu
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
cut() { python3 -I tests/yaml_lambda.py "$@"; }
d=common/d1001
cut block $d/breakdown_go.yaml 'motion_settle();' > "$out/go_before.inc"
cut block $d/breakdown_go.yaml 'id(page_settle).execute(' > "$out/go_after.inc"
cut block $d/page_settle.yaml 'lv_refr_now(nullptr);' > "$out/settle_draw.inc"
cut block $d/page_settle.yaml 'motion_flush();' > "$out/settle_start.inc"
cut range $d/page_settle.yaml 'return !have;' 'return !have;' | sed 's/.*lambda: //' > "$out/settle_if.inc"
cut block $d/entry_log.yaml 'FrameWindow &fw = frame_window();' > "$out/entry_log.inc"
cut block $d/rotation_read.yaml 'using namespace luxtokens_ui;' > "$out/read.inc"
cut block common/base-d1001.yaml 'luxtokens_net::usage_deliver();' > "$out/deliver.inc"
g++ -std=c++17 -w -I"$out" -I. -isystem "$1" -o "$out/t" tests/page_motion/scenarios.cpp
"$out/t"
