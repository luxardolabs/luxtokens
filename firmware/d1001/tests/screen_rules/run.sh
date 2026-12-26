#!/bin/bash
# The lines of the page scripts that decide what is shown, cut from their YAML and run over stand-ins
# for the widgets (scenarios.cpp). Part of `make unit`, in the simulator image.
# Usage, from firmware/d1001: tests/screen_rules/run.sh <ArduinoJson src>
set -eu
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
cut() { python3 -I tests/yaml_lambda.py "$@"; }
d=common/d1001
cut range $d/paint_clock.yaml 'ClockSpend spend = ' 'set(id(ck_month_lbl)' > "$out/clock.inc"
cut range $d/rotation_start.yaml 'std::vector<Slot> old = ' 'r.slots = rotation_slots(' > "$out/start.inc"
cut range $d/rotation_start.yaml 'RotationPlace place = ' 'else r.index = place.index;' >> "$out/start.inc"
cut range $d/modal_settings.yaml 'DisplaySettings &s = display_settings();' 'id(settings_save).execute(brightness_body' > "$out/slider.inc"
cut range $d/paint_header.yaml 'lv_obj_set_hidden(spark_none' 'lv_obj_set_hidden(spark_none' > "$out/spark.inc"
cut range common/base-d1001.yaml 'int tz_off = root["timezone_offset_minutes"] | 0;' '(long long)id(ntp).now().timestamp);' > "$out/zone.inc"
echo '}' >> "$out/zone.inc"
cut range $d/rotation_tick.yaml 'NIGHT_READ_MS)' 'id(fetch_overview).execute();' > "$out/night.inc"
echo '}' >> "$out/night.inc"
cut range $d/paint_trends.yaml 'auto insights = ' 'auto insights = ' > "$out/when.inc"
cut range $d/paint_trends.yaml 'std::string hours_none = ' 'std::string hours_none = ' > "$out/when_none.inc"
g++ -std=c++17 -w -I"$out" -I. -isystem "$1" -o "$out/t" tests/screen_rules/scenarios.cpp
"$out/t"
