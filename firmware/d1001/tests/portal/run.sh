#!/bin/bash
# The setup portal's own C++ and the YAML's WiFi lambdas over stand-ins for ESPHome and the radio
# (scenarios.cpp, stub/), under the address and undefined-behaviour sanitizers. Part of `make unit`, in
# the simulator image; run from firmware/d1001.
set -eu
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
base=common/base-d1001.yaml
portal=components/luxwx_captive_portal
cut() { python3 -I tests/yaml_lambda.py "$@"; }
cut block $base 'Setup PIN made' > "$out/pin.inc"
cut block $base 'wifi::global_wifi_component->set_ap(ap)' > "$out/pin_set.inc"
cut range $base 'wifi_config_t sta_conf;' 'ESP_LOGI("sm", "Saved STA SSID' > "$out/saved_first.inc"
{ echo 'wifi_config_t sta_conf;'; cut range $base 'if (wifi::global_wifi_component->has_sta()' 'id(saved_ssid) = esphome_ssid;'; echo '}'; } > "$out/saved_again.inc"
# state_machine's choice of server and identity, from the install page's block on, with the image's built-in server a variable.
cut range $base 'for (int tries = 0; tries < 2 && luxwx_nvs::read_string("server_url").empty(); tries++) {' 'luxtokens_portal::remember(live, kept, boot.server);' \
  | sed 's/"${api_base}"/builtin_server/g' > "$out/boot_server.inc"
# on_boot's reading of an update just started, before the server is chosen.
cut block $base 'const esp_partition_t *running = esp_ota_get_running' | sed 's/"${api_base}"/builtin_server/g' > "$out/boot_update.inc"
cut block $base 'luxwx_nvs::kept_erase_all();' > "$out/factory_reset.inc"
cut block d1001.yaml 'Scan cache: %d results' > "$out/list.inc"
awk '/^template<typename T> class FixedVector/{p=1} p{print} p&&/^};/{exit}' /esphome/esphome/core/helpers.h > "$out/fixedvector.inc"
flags="-std=gnu++20 -g -O1 -w -fsanitize=address,undefined -DUSE_CAPTIVE_PORTAL -DUSE_ESP32 -I$out -Itests/portal/stub -I$portal -Icomponents/luxwx_nvs -Icommon/d1001"
# The scan lock is real only in a build that asks for it (the component's __init__.py).
if grep -q '^    wifi.request_wifi_scan_results_lock()' $portal/__init__.py; then flags="$flags -DUSE_WIFI_SCAN_RESULTS_LOCK"; fi
for f in $portal/dns_server_esp32_idf.cpp $portal/captive_portal.cpp components/luxwx_nvs/luxwx_nvs.cpp tests/portal/scenarios.cpp; do
  g++ $flags -c $f -o "$out/$(basename $f .cpp).o" & pids="${pids:-} $!"
done
for p in $pids; do wait "$p"; done
g++ $flags "$out"/*.o -o "$out/t" -lpthread
export ASAN_OPTIONS=detect_leaks=0
failed=0
"$out/t" || failed=1
"$out/t" race > "$out/race.log" 2>&1 || { grep -m3 -E 'ERROR|SUMMARY' "$out/race.log"; echo "portal: the scan list is read while a scan replaces it"; failed=1; }
exit $failed
