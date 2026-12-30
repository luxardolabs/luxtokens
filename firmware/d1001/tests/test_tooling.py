"""The build's own checks refuse what they are there to refuse: check_secrets, layout-check, and the
Makefile's recipes, cut from it and run with stand-ins for make, compose and the simulator. Run with
`make unit`, from firmware/d1001, in the simulator image."""

import os
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAKEFILE = (ROOT / "Makefile").read_text()
FAILURES: list[str] = []


def expect(ok: bool, what: str) -> None:
    if not ok:
        print(f"FAIL {what}")
        FAILURES.append(what)


def recipe(target: str, until: str = "", **values: str) -> str:
    """The target's recipe as shell, up to the line starting `until`, its $(name)s replaced."""
    lines = []
    for line in MAKEFILE.split(f"\n{target}:", 1)[1].split("\n")[1:]:
        if not line.startswith("\t") or (until and line.startswith(until)):
            break
        lines.append(re.sub(r"^\t@?", "", line))
    text = "\n".join(lines).replace("$(dir $(BENCH_LOG))", ".")
    for name, value in values.items():
        text = text.replace(f"$({name})", value)
    left = re.findall(r"(?<!\$)\$\([^)]*\)", text)
    if left:
        raise SystemExit(f"{target}: not replaced: {left}")
    return "set -e\n" + text.replace("$$", "$")


def bash(script: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script], cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True, timeout=60
    )


def tool(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/bash\n{body}\n")
    path.chmod(0o755)


def secrets(work: Path) -> None:
    good = "ota_password: GOOD-STANDIN-0123456789\n"
    (work / "secrets.yaml").write_text(good)
    (work / "common" / "d1001").mkdir(parents=True)
    run = [sys.executable, str(ROOT / "tooling/check_secrets.py"), str(work / "secrets.yaml")]
    expect(subprocess.run(run, capture_output=True).returncode == 0, "check_secrets: a filled secrets.yaml passes")
    for folder in ("common", "common/d1001"):
        second = work / folder / "secrets.yaml"
        second.write_text(good)
        out = subprocess.run(run, capture_output=True, text=True)
        expect(out.returncode == 1 and str(second) in out.stdout, f"check_secrets: a second one in {folder} is refused")
        second.unlink()
    # A value YAML reads as a tag, an alias, a flow or a date: refused by its line, never printed.
    value = "STANDIN0123456789"
    for bad in (f"!{value}", f"*{value}", f"[{value}", f'"{value}', f"%{value}", f"@{value}", "2026-99-99"):
        (work / "secrets.yaml").write_text(f"wifi_ssid: x\nota_password: {bad}\n")
        out = subprocess.run(run, capture_output=True, text=True)
        said = out.stdout + out.stderr
        expect(out.returncode == 1 and "REFUSING" in out.stdout and "Traceback" not in said, f"check_secrets: {bad[0]}... is refused")
        expect(value not in said, f"check_secrets: {bad[0]}... never prints the value")


def settings(work: Path) -> None:
    """The servers and the registry come from Makefile.local, and a machine with none still builds."""

    def make(*args: str) -> subprocess.CompletedProcess[str]:
        own = ("REGISTRY", "DEV_DOMAIN", "PROD_DOMAIN", "MAKEFLAGS", "API", "DEV_API", "PROD_API", "RELEASE_API")
        env = {k: v for k, v in os.environ.items() if k not in own}
        return subprocess.run(["make", *args], cwd=work, env=env, capture_output=True, text=True, timeout=60)

    def servers(*args: str) -> list[str]:
        """The build's api_base, web_base and web_host, as ESPHome's command line is given them."""
        lines = make("-n", *args).stdout.replace("\\\n", " ").splitlines()
        words = shlex.split(next((line for line in lines if " -s api_base " in line), ""))
        given = {words[i + 1]: words[i + 2] for i, word in enumerate(words) if word == "-s"}
        return [given.get(name, "not given") for name in ("api_base", "web_base", "web_host")]

    work = work / "firmware" / "d1001"
    work.mkdir(parents=True)
    (work / "Makefile").write_text(MAKEFILE)
    for target in ("compile", "flash", "release-firmware"):
        got = servers(target)
        expect(got == ["", "", ""], f"{target}, no settings: no server built in, got {got}")
    expect("-no-server-" in make("-n", "compile").stdout, "compile, no settings: the image's name says so")
    local = work.parent.parent / "Makefile.local"
    local.write_text(
        "REGISTRY := registry.example:5000\nDEV_DOMAIN := example.net\nPROD_DOMAIN := example.org\n"
    )
    for args, host in (
        (["compile"], "dev-luxtokens.example.net"),
        (["flash"], "dev-luxtokens.example.net"),
        (["compile", "API=$(PROD_API)"], "luxtokens.example.org"),
        (["compile", "DEV_API=https://dev.example.org/"], "dev.example.org"),
        (["release-firmware", "RELEASE_API=https://lux.example.org/"], "lux.example.org"),
    ):
        got = servers(*args)
        expect(got == [f"https://{host}", f"https://{host}", host], f"{' '.join(args)}: {host} built in, got {got}")
        for image in ("factory", "ota") if args[0] == "compile" else ():
            named = re.search(rf"cp \S+ \S+-{re.escape(host)}-\S+\.{image}\.bin", make("-n", *args).stdout)
            expect(named is not None, f"{' '.join(args)}: the {image} image is named for {host}")
    local.write_text("PROD_URL := https://luxtokens.example.org\n")
    expect("set PROD_DOMAIN there" in make("-n", "compile").stderr, "a PROD_URL make does not read: make says what to set")
    local.write_text("PROD_URL := https://luxtokens.example.org\nPROD_DOMAIN := example.org\n")
    expect("PROD_DOMAIN" not in make("-n", "compile").stderr, "both set: nothing to say")
    local.write_text("REGISTRY := registry.example:5000\nDEV_DOMAIN := example.net\nPROD_DOMAIN := example.org\n")
    flashing(work)
    # An install page's block names the server before the one built in: `make flash` blanks it first.
    where = re.search(r"^lxcfg,\s*data,\s*\S+\s*(0x\w+),\s*(0x\w+),", (ROOT / "partitions-d1001.csv").read_text(), re.M)
    blank = f" erase-region {where[1]} {where[2]}" if where else "no lxcfg partition"
    said = make("-n", "flash").stdout
    expect(blank in said and said.index(blank) < said.index(" upload "), "flash: the install page's block blanked first")
    expect(blank not in make("-n", "flash", "API=").stdout, "flash with no server built in: the block is kept")
    got = servers("compile", "API=http://10.0.0.5:8000/")
    plain = "http://10.0.0.5:8000"
    expect(got == [plain, plain, "10.0.0.5:8000"], f"compile for a plain http server, got {got}")
    expect(servers("release-firmware") == ["", "", ""], "release-firmware: no server built in, whatever the settings")
    expect("registry.example:5000/" in make("-n", "host-pull").stdout, "host-pull: the registry from Makefile.local")
    seen = make("--eval=seen: ; @echo compose sees $$REGISTRY", "seen").stdout
    expect("compose sees registry.example:5000" in seen, "a recipe's environment: the registry, for compose.yml")
    # Compose reads every service's image, the simulator's too, when the published build runs with no settings.
    expect("${REGISTRY:?" not in (ROOT / "compose.yml").read_text(), "compose.yml: loads with no REGISTRY")
    local.unlink()
    for target, missing in (
        ("dev-display-register", "DEV_API"),
        ("dev-answers", "DEV_API"),
        ("dev-settings", "DEV_API"),
        ("host-pull", "REGISTRY"),
    ):
        out = make(target)
        expect(out.returncode != 0 and f"{missing} is empty" in out.stderr, f"{target}, no settings: refused on stderr")


def flashing(work: Path) -> None:
    """What `make flash` runs, given to a stand-in docker that takes only the flags `compose run` has."""
    (work / "bin").mkdir()
    port, log = work / "ttyTEST", work / "docker.log"
    port.write_text("")
    tool(
        work / "bin/docker",
        'echo "$DEVICE|$DEVICE_GID|$*" >> "$LOG"; all=$*; seen=${all#* run }\n'
        'set -- $seen; while [ "${1#-}" != "$1" ]; do case $1 in --rm | -T) shift ;; --entrypoint) shift 2 ;; '
        '*) echo "unknown flag: $1" >&2; exit 125 ;; esac; done\n'
        'case $1 in esphome | esphome-usb) ;; *) exit 126 ;; esac\n[ -z "$FAIL" ] || case "$*" in *"$FAIL"*) exit 9 ;; esac',
    )

    def flash(fail: str = "", device: Path = port, *args: str) -> tuple[int, list[str]]:
        log.write_text("")
        env = {**os.environ, "PATH": f"{work / 'bin'}:{os.environ['PATH']}", "LOG": str(log), "FAIL": fail}
        for name in ("API", "DEV_API", "MAKEFLAGS", "DEVICE", "DEVICE_GID"):
            env.pop(name, None)
        out = subprocess.run(
            ["make", "flash", f"DEVICE={device}", *args], cwd=work, env=env, capture_output=True, text=True, timeout=60
        )
        return out.returncode, [line for line in log.read_text().splitlines() if "check_secrets" not in line]

    rc, ran = flash()
    steps = [next((s for s in (" compile ", " erase-region ", " upload ", " logs ") if s in line), line) for line in ran]
    expect(rc == 0 and steps == [" compile ", " erase-region ", " upload ", " logs "], f"flash: its steps in order, got {rc}, {steps}")
    erase = f"run --rm --entrypoint esptool esphome-usb --chip esp32p4 --port {port} --after no-reset erase-region 0xC20000 0x1000"
    expect(len(ran) == 4 and ran[1].endswith(erase), f"flash: the erase as esptool takes it, got {ran[1:2]}")
    gid = port.stat().st_gid
    given = [line.startswith(f"{port}|{gid}|") and " esphome-usb " in line for line in ran]
    expect(given == [False, True, True, True], f"flash: the port and its group given to each step on the display, got {given}")
    for step, count in (("compile", 1), ("erase-region", 2), ("upload", 3)):
        rc, ran = flash(step)
        expect(rc != 0 and len(ran) == count, f"flash: stops when {step} fails, got {rc} after {len(ran)} steps")
    rc, ran = flash("", port, "API=")
    expect(rc == 0 and len(ran) == 3 and not any("erase-region" in line for line in ran), "flash, no server built in: nothing erased")
    rc, ran = flash("", work / "ttyNONE")
    expect(rc != 0 and not ran, "flash with no display: refused before anything runs")


def layout(work: Path) -> None:
    check_page = runpy.run_path(str(ROOT / "tooling/check_layout.py"))["check_page"]
    for shape, faults in (("{ type: FLEX }", 1), ("vertical", 1), ("2x2", 1), ("none", 0)):
        page = work / "page_x.yaml"
        page.write_text(
            "id: p\nwidgets:\n  - obj:\n      id: body\n      layout: { type: FLEX }\n      widgets:\n"
            f"        - obj:\n            id: row\n            layout: {shape}\n            widgets:\n"
            "              - label: { id: a, x: 10 }\n"
        )
        expect(len(check_page(page)) == faults, f"layout-check: a label placed in a '{shape}' box")


def tree_state(work: Path) -> None:
    found = re.search(r"^DIRTY\s*:=\s*\$\(shell (.*)\)$", MAKEFILE, re.M)
    ask = found.group(1).replace("$$", "$") if found else "false"
    folder = work / "repo" / "firmware" / "d1001"
    folder.mkdir(parents=True)
    env = {"GIT_CEILING_DIRECTORIES": str(work), "HOME": str(work)}
    expect(bash(ask, folder, **env).stdout.strip() == "-dirty", "a tree git cannot answer for counts as changed")
    made = bash(
        "cd ../.. && git init -q . && echo 1 > VERSION && echo a > firmware/d1001/x && git add -A && "
        "git -c user.name=t -c user.email=t@example.invalid commit -qm x",
        folder,
        **env,
    )
    expect(made.returncode == 0, f"a repository to ask: {made.stderr}")
    expect(bash(ask, folder, **env).stdout.strip() == "", "a clean tree is clean")
    (folder / "x").write_text("b")
    expect(bash(ask, folder, **env).stdout.strip() == "-dirty", "a changed tree is dirty")


def bench(work: Path) -> None:
    tool(work / "make", 'for a in "$@"; do case $a in HOST_ARGS=*) echo "$a" > args;; esac; done')
    tool(work / "compose", 'exec bash -c "${@: -1}"')
    tool(
        work / "sim",
        's=$(sed "s/.*host_screen \\([0-9]*\\).*/\\1/" args)\n[ "$s" != "$CRASH" ] || kill -SEGV $$\n[ "$s" != "$SILENT" ] || exit 0\n'
        'echo "[12:00:00][I][bench:001]: screen $s: redraw median 4000 us, longest 5000 us (5 redraws)"',
    )
    loop = recipe(
        "host-bench",
        "\t@if [ -f",
        HOST_SRC=".",
        BENCH_LOG="bench.log",
        BENCH_PAGES="12 13",
        MAKE="./make",
        COMPOSE="./compose",
        HOST_BIN="./sim",
    )
    ran = bash(loop, work, CRASH="none", SILENT="none")
    timed = (work / "bench.log").read_text().count("redraw median")
    expect(ran.returncode == 0 and timed == 4, f"host-bench: every page timed (exit {ran.returncode}, {timed} of 4)")
    ran = bash(loop, work, CRASH="none", SILENT="13")
    expect(ran.returncode != 0 and "screen 13" in ran.stdout, "host-bench: a page never timed fails it")
    ran = bash(loop, work, CRASH="13", SILENT="none")
    expect(ran.returncode != 0 and "screen 13" in ran.stdout, "host-bench: a page that crashes the simulator fails it")


def dots(work: Path) -> None:
    tool(work / "magick", 'exec convert "$@"')
    (work / "common" / "d1001").mkdir(parents=True)
    check = recipe("host-check-dots", DOT_PAGES="header", SHOTS=".")
    for bg, ink, card in (
        ("#0d1014", "#d6dde5", "#141920"),
        ("#ffffff", "#000000", "#fafafa"),
        ("#fbf8f3", "#2b2620", "#ffffff"),
    ):
        (work / "common/d1001/host_palette.h").write_text(f'"bg":"{bg}"\n')
        for drawn in ("", ink, card):
            mark = f'-fill "{drawn}" -draw "rectangle 100,775 500,795"' if drawn else ""
            made = bash(f'convert -size 1280x800 "xc:{bg}" {mark} d1001-header.png', work)
            expect(made.returncode == 0, f"a screenshot on {bg}: {made.stderr}")
            ran = bash(check, work, PATH=f"{work}:{os.environ['PATH']}")
            state = f"{drawn} drawn in it" if drawn else "clear"
            expect(ran.returncode == int(bool(drawn)), f"host-check-dots on {bg}, {state}: exit {ran.returncode} {ran.stderr}")


def snapshots(_: Path) -> None:
    service = (ROOT / "compose.yml").read_text().split("\n  esphome-host:", 1)[1]
    settings = "\n".join(line for line in service.split("\n") if not line.strip().startswith("#"))
    own = "X11-unix" not in settings and "network_mode: host" not in settings
    expect(own, "a snapshot's X server is its container's own")


def main() -> int:
    for check in (secrets, settings, layout, tree_state, bench, dots, snapshots):
        with tempfile.TemporaryDirectory() as work:
            check(Path(work))
    if FAILURES:
        print(f"test_tooling: {len(FAILURES)} failure(s)")
        return 1
    print("tooling: all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
