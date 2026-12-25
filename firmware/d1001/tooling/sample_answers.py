"""The simulator's sample answers (sample/*.json, `-s host_data sample`): what a server answers a
display on made-up usage. `make docs-pictures` fetches them from its throwaway stack
(tooling/dev_display.py answers) and this finishes them:

    python3 tooling/sample_answers.py <fetched dir> <minutes its zone is ahead of UTC> <out dir>

- Every instant moves by the zone's offset, since the simulator shows UTC: the working afternoon the
  stack was drawn at reads as one.
- The display's config is left out: the simulator has its own.
- The machines' CPU and memory are made up here, for the stack reads no InfluxDB: one day of each,
  minute by minute, that every span and sort is cut from.
"""

import json
import os
import random
import re
import sys
from datetime import UTC, datetime, timedelta

SPANS = {"1h": 1, "3h": 3, "6h": 6, "12h": 12, "24h": 24}
SORTS = ("name", "cpu", "mem")
BUCKETS = 72
MINUTES = 24 * 60
GIB = 1024**3
_INSTANT = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)$")

# (name, cores, memory GiB, idle CPU %, jobs a day, a job's typical CPU %, its minutes, memory in use %)
MACHINES = [
    ("build-01", 32, 126, 3, 60, 55, 9, 22),
    ("gpu-01", 64, 251, 6, 9, 60, 70, 38),
    ("homelab", 4, 16, 9, 30, 25, 4, 41),
    ("laptop", 12, 36, 8, 70, 30, 6, 63),
    ("nas", 8, 32, 5, 12, 28, 35, 24),
    ("studio", 16, 63, 7, 80, 42, 10, 47),
]


def moved(value: object, by: timedelta) -> object:
    """`value` with every UTC instant in it moved."""
    if isinstance(value, dict):
        return {k: moved(v, by) for k, v in value.items()}
    if isinstance(value, list):
        return [moved(v, by) for v in value]
    if isinstance(value, str) and _INSTANT.match(value):
        return _iso(datetime.fromisoformat(value) + by)
    return value


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def machine_day(rng: random.Random, idle: float, jobs: int, height: float, minutes: float, used: float) -> dict[str, list[float]]:
    """A machine's last day, a value a minute: work comes in bursts over an idle hum, its memory
    rises with it, and the page cache fills behind it until something drops it."""
    work = [0.0] * MINUTES
    for _ in range(jobs):
        start = rng.randrange(MINUTES)
        load = height * rng.lognormvariate(0, 0.45)
        for m in range(start, min(MINUTES, start + 1 + int(rng.expovariate(1 / minutes)))):
            work[m] += load * rng.uniform(0.8, 1.1)
    out: dict[str, list[float]] = {k: [] for k in ("user", "system", "iowait", "used", "cache")}
    warm, cache = 0.0, rng.uniform(12, 22)
    for w in work:
        total = min(97.0, idle * rng.uniform(0.6, 1.5) + w)
        wait = total * rng.uniform(0.0, 0.07) + (rng.uniform(4, 14) if rng.random() < 0.02 else 0)
        system = total * rng.uniform(0.12, 0.22)
        out["user"].append(max(0.0, total - system - wait))
        out["system"].append(system)
        out["iowait"].append(wait)
        warm += (total - warm) * 0.03
        out["used"].append(min(88.0, used + warm * 0.28 + rng.uniform(-0.3, 0.3)))
        cache = cache * rng.uniform(0.5, 0.75) if rng.random() < 0.002 else cache + total * 0.0012
        cache = min(cache, 95 - out["used"][-1])
        out["cache"].append(cache)
    return out


def hosts(read_at: datetime, seed: int = 7) -> dict[str, dict[str, object]]:
    """Every hosts answer the simulator reads, by its file's name (GET /usage/hosts, docs/API.md)."""
    rng = random.Random(seed)
    days = [(m, machine_day(rng, *m[3:])) for m in MACHINES]
    swap = {"laptop": 7.0, "studio": 1.5}
    out: dict[str, dict[str, object]] = {}
    for span, hours in SPANS.items():
        each = hours * 60 / BUCKETS

        def band(values: list[float], hours: int = hours, each: float = each) -> dict[str, object]:
            last = values[-hours * 60 :]
            cut = [last[int(i * each) : max(int(i * each) + 1, int((i + 1) * each))] for i in range(BUCKETS)]
            return {
                "start": _iso(read_at - timedelta(hours=hours)),
                "bucket_seconds": int(each * 60),
                "values": [round(sum(c) / len(c), 1) for c in cut],
            }

        rows = []
        for (name, cores, gib, *_), day in days:
            level = swap.get(name)
            row: dict[str, object] = {
                "host": name,
                "reporting": True,
                "cores": cores,
                "mem_used_bytes": int(day["used"][-1] / 100 * gib * GIB),
                "mem_total_bytes": gib * GIB,
                "cpu": {k: band(day[k]) for k in ("user", "system", "iowait")},
                "mem": {k: band(day[k]) for k in ("used", "cache")},
                "swap": band([level + 0.02 * u for u in day["used"]]) if level else None,
            }
            rows.append((name, sum(day[k][-1] for k in ("user", "system", "iowait")), day["used"][-1], row))
        for sort in SORTS:
            by = {"name": lambda r: r[0], "cpu": lambda r: -r[1], "mem": lambda r: -r[2]}[sort]
            data = {
                "read_at": _iso(read_at),
                "stale": False,
                "config_version": 1,
                "span": span,
                "sort": sort,
                "hosts": [r[3] for r in sorted(rows, key=by)],
            }
            out[f"hosts-{span}" + ("" if sort == "name" else f"-{sort}")] = {"data": data}
    return out


def main(fetched: str, offset_minutes: int, out_dir: str) -> int:
    by = timedelta(minutes=offset_minutes)
    answers: dict[str, object] = {}
    for name in sorted(os.listdir(fetched)):
        stem, ext = os.path.splitext(name)
        if ext == ".json" and stem != "config" and not stem.startswith("hosts-"):
            with open(os.path.join(fetched, name), encoding="utf-8") as f:
                answers[stem] = moved(json.load(f), by)
    overview = answers.get("overview")
    if not isinstance(overview, dict):
        print(f"REFUSING: no overview answer in {fetched}", file=sys.stderr)
        return 1
    answers.update(hosts(datetime.fromisoformat(overview["data"]["read_at"])))
    os.makedirs(out_dir, exist_ok=True)
    for old in os.listdir(out_dir):
        if old.endswith(".json") and old[: -len(".json")] not in answers:
            os.remove(os.path.join(out_dir, old))
    for stem, answer in answers.items():
        with open(os.path.join(out_dir, stem + ".json"), "w", encoding="utf-8") as f:
            json.dump(answer, f, separators=(",", ":"), ensure_ascii=False)
            f.write("\n")
    print(f"{len(answers)} sample answers in {out_dir}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 4:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1], int(sys.argv[2]), sys.argv[3]))
