#!/bin/bash
# A 200 /config answer that is no config (scenarios.cpp). Part of `make unit`, in the simulator image.
# Usage, from firmware/d1001: tests/config_answer/run.sh <ArduinoJson src>
set -eu
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
python3 -I - "$out/answer.inc" <<'E'
import sys

text = open("common/base-d1001.yaml").read()
start = text.index("[](const luxtokens_net::UsageResult &res) {", text.index("- id: do_fetch_config"))
fields = text.index("              auto safe_str =", start)
last = text.index("              return true;\n            });", fields)
end = text.index("\n          });\n", last)
# The fields between are not read here: an answer that reaches them is a config.
open(sys.argv[1], "w").write(text[start:fields] + "  id(cycle_config_ok) = true;\n" + text[last:end] + "\n}\n")
E
g++ -std=c++17 -w -I"$out" -I. -isystem "$1" -o "$out/t" tests/config_answer/scenarios.cpp
"$out/t"
