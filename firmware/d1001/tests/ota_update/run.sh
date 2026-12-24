#!/bin/bash
# The update scripts of common/base-d1001.yaml over a model of ESP-IDF's update slots, HTTP client and
# watchdog (scenarios.cpp). Part of `make unit`, in the simulator image; run from firmware/d1001.
set -eu
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
base=common/base-d1001.yaml
cut() { python3 -I tests/yaml_lambda.py "$@"; }
cut block $base 'const esp_partition_t *running = esp_ota_get_running' > "$out/boot.inc"
cut block $base 'uint8_t fail_count = luxwx_nvs::read_u8("ota_fails")' > "$out/gate.inc"
cut block $base '// Draw the update page now: the download below' > "$out/dl.inc"
cut block $base 'ota_confirm_overdue(id(ota_success_pending)' > "$out/overdue.inc"
cut block $base 'OTA validated' > "$out/confirm.inc"
cut range $base 'id(firmware_url) = safe_str("firmware_url");' 'resolve("ota_low_battery")' > "$out/offer.inc"
cut inline $base '# Step 3: OTA' firmware_url > "$out/offered.inc"
g++ -std=c++17 -w -fpermissive -I"$out" -I. -o "$out/t" tests/ota_update/scenarios.cpp
"$out/t"
