#!/bin/bash
# The display's state machine, claiming, config cycle and low-battery scripts (common/base-d1001.yaml),
# run on ESPHome's own Action, Script and Scheduler code with a virtual clock (scenarios.cpp): WiFi late
# after a power cut, a claim made late or with the clock not yet set, an unclaim, a flat battery. Fails
# naming each scenario that does not end where it should. Part of `make unit`, in the simulator image.
#
# Usage, from firmware/d1001: tests/state_machine/run.sh <ArduinoJson src> [base-d1001.yaml]
set -eu
json=$1
yaml=${2:-common/base-d1001.yaml}
here=tests/state_machine
core=/esphome/esphome
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
python3 -I $here/gen.py "$yaml" "$out"
flags="-std=gnu++20 -O0 -w -I$here/inc -I/esphome -I$out -I. -isystem $json"
pids=
for f in application component scheduler helpers alloc_helpers time_64; do
  g++ $flags -c $core/core/$f.cpp -o "$out/$f.o" & pids="$pids $!"
done
g++ $flags -c $core/components/script/script.cpp -o "$out/script.o" & pids="$pids $!"
g++ $flags -Dprivate=public -Dprotected=public -c $here/scenarios.cpp -o "$out/scenarios.o" & pids="$pids $!"
for p in $pids; do wait "$p"; done
g++ -o "$out/scenarios" "$out"/*.o -lpthread

scenarios="outage_60s outage_3min outage_15m40 outage_20min outage_unclaimed no_server
  claim_clock_kept claim_clock_late claim_after_40min claim_server_late unclaimed_then_claimed
  unclaimed_clock_wait improv_ntp_late improv_clock press_100ms probes_boot probes_sched
  low_batt_usb low_batt_plugged low_batt_stays low_batt_flap unclaimed_claimed_at_once
  light_night light_off light_day"
# Each scenario is its own process; a few at a time. One that fails leaves no .ok.
echo "$scenarios" | tr -s ' ' '\n' | OUT=$out xargs -P 4 -I{} sh -c '"$OUT/scenarios" {} > "$OUT/{}.log" 2>&1 && : > "$OUT/{}.ok"; true'
failed=0
for s in $scenarios; do
  [ -e "$out/$s.ok" ] || { tail -2 "$out/$s.log"; failed=$((failed + 1)); }
done
if [ $failed -gt 0 ]; then echo "state_machine: $failed scenario(s) failed"; exit 1; fi
echo "state_machine: all passed"
