"""The simulator's sample answers (tooling/sample_answers.py, sample/): every answer the pictures draw
is there, none names a real machine, account or project, and the machines' made-up day is one day
whatever the span. Run with `make unit`, from firmware/d1001."""

import json
import re
import runpy
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8").replace("\\\n", " ")
SAMPLE = {p.stem: p.read_text(encoding="utf-8") for p in (ROOT / "sample").glob("*.json")}
DISPLAY = runpy.run_path(str(ROOT / "tooling" / "dev_display.py"))
MADE = runpy.run_path(str(ROOT / "tooling" / "sample_answers.py"))
FAILURES: list[str] = []


def expect(ok: bool, what: str) -> None:
    if not ok:
        print("FAIL test_sample_answers:", what)
        FAILURES.append(what)


# Every answer a page reads, and every TRENDS and HOSTS choice the Makefile draws.
wanted = {name for name, _ in DISPLAY["_answers"]([])}
drawn = re.search(r"^TRENDS_CHOICES := (.*)$", MAKEFILE, re.M)
choices = drawn.group(1).split() if drawn else []
expect(len(choices) > 5, "the Makefile's TRENDS_CHOICES are not where this test reads them")
wanted |= {"trends-" + c.replace(",", "-") for c in choices if ":" not in c}
for span, sort in re.findall(r"18:host_hosts:(\w+),(\w+)", MAKEFILE):
    wanted.add(f"hosts-{span}" + ("" if sort == "name" else f"-{sort}"))
expect(wanted <= set(SAMPLE), f"not in sample/: {sorted(wanted - set(SAMPLE))}")

# Nothing real: accounts at example.com, the made-up machines and projects, no display's config.
expect("config" not in SAMPLE, "a display's config is in sample/")
text = "".join(SAMPLE.values())
domains = set(re.findall(r"[\w.+-]+@([\w.-]+)", text))
expect(domains == {"example.com"}, f"accounts at {sorted(domains)}")
expect(not re.search(r"(?i)\blux[a-z]+", text), "a real project's name is in sample/")
machines = {m[0] for m in MADE["MACHINES"]}
# Every other name an answer may hold: scripts/screens/demo.py's, Claude Code's own, the server's.
KNOWN = machines | set(
    """web-shop api infra data-pipeline billing docs-site mobile-app alex@example.com sam@example.com
    code-review write-docs release db-migration tracker postgres browser Explore code-reviewer test-runner
    general-purpose Bash Read Edit Grep Write Agent WebFetch Stop UserPromptSubmit PreToolUse:Bash
    PostToolUse:Edit SessionStart:startup claude-opus-5-6 claude-sonnet-5-6 claude-haiku-5-5 opus-5-6
    sonnet-5-6 haiku-5-5 opus sonnet haiku high medium xhigh main subagent (none) other input output
    input_tokens output_tokens cache_read_tokens cache_write_tokens sessions""".split()
) | {"cache read", "cache write", "this week", "this month"}
NAMED = {"host", "repo", "user", "key", "label", "name", "agent", "tool", "type", "skill", "mcp", "model", "effort"}


def names(value: object, key: str = "") -> set[str]:
    """Every text under a key that names something, lists included."""
    if isinstance(value, dict):
        return {n for k, v in value.items() for n in names(v, k)}
    if isinstance(value, list):
        return {n for v in value for n in names(v, key)}
    return {value} if isinstance(value, str) and key in NAMED else set()


found = {n for answer in SAMPLE.values() for n in names(json.loads(answer))}
expect({"web-shop", "studio"} <= found, "the names are not where this test reads them")
expect(found <= KNOWN, f"names past the made-up ones: {sorted(found - KNOWN)}")
planted = {"data": {"rows": [{"label": "someones-box"}], "filter_values": {"repo": ["someones-project"]}}}
expect(names(planted) - KNOWN == {"someones-box", "someones-project"}, "a planted name is not seen")

# An instant moves with the zone; a date and a figure do not.
at = {"at": "2026-12-24T17:00:00Z", "day": "2026-12-24", "rows": [{"at": "2026-12-24T23:30:00+00:00", "n": 3}]}
moved = MADE["moved"](at, timedelta(minutes=-60))
expect(
    moved == {"at": "2026-12-24T16:00:00Z", "day": "2026-12-24", "rows": [{"at": "2026-12-24T22:30:00Z", "n": 3}]},
    f"moved: {moved}",
)

# One day of each machine: its last hour is the same work in the 1 h answer as in the 24 h one, no
# machine is past 100 %, and the sort by memory orders them.
answers = MADE["hosts"](datetime(2026, 12, 24, 16, 30, tzinfo=UTC))
hour = {h["host"]: h for h in answers["hosts-1h"]["data"]["hosts"]}
day = {h["host"]: h for h in answers["hosts-24h"]["data"]["hosts"]}
for host, row in hour.items():
    fine = sum(row["cpu"]["user"]["values"]) / 72
    coarse = sum(day[host]["cpu"]["user"]["values"][-3:]) / 3  # its last three buckets, of 20 min
    expect(abs(fine - coarse) < 1.5, f"{host}: {fine:.1f} % over the last hour, {coarse:.1f} % in the day's")
    for i in range(72):
        busy = sum(day[host]["cpu"][k]["values"][i] for k in ("user", "system", "iowait"))
        held = sum(day[host]["mem"][k]["values"][i] for k in ("used", "cache"))
        expect(0 <= busy <= 100 and 0 <= held <= 100, f"{host}: {busy} % busy, {held} % of memory")
in_use = [h["mem_used_bytes"] / h["mem_total_bytes"] for h in answers["hosts-6h-mem"]["data"]["hosts"]]
expect(all(h["reporting"] is True for h in hour.values()), "a sample machine does not say it is reporting")
expect(in_use == sorted(in_use, reverse=True), f"by memory: {in_use}")

if FAILURES:
    sys.exit(1)
print("test_sample_answers: all passed")
