#!/bin/bash
# The usage task and its HTTP client (usage_worker.h, usage_client.h) over loopback sockets, on a
# stand-in for ESP-IDF's client and FreeRTOS (stub/). Part of `make unit`, in the simulator image; run
# from firmware/d1001.
set -eu
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
g++ -std=c++17 -pthread -w -Itests/usage_net/stub -I. -o "$out/t" tests/usage_net/scenarios.cpp
timeout 60 "$out/t"
