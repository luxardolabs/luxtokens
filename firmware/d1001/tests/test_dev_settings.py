"""tooling/dev_display.py `settings` against a stub server on the loopback that keeps one display's
settings as dev does (docs/API.md, PATCH /api/v1/devices/{id}/settings): a server that saves and
refuses as the contract says passes; one that does not save, or does not move config_version, fails;
either way the display's own settings are put back at the end, the key is never printed, and a
redirect is never followed. Run with `make unit`, from firmware/d1001.
"""

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading

KEY = "lxt_dev_TEST_KEY_0123456789abcdef"
TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tooling", "dev_display.py")
PACKS = ["ember", "fjord", "mono"]
STATE: dict[str, object] = {}
MODE = {"broken": "", "redirected": 0}


def _reset() -> None:
    STATE.clear()
    STATE.update(day=80, pack="ember", scheme="dark", version=1)
    MODE["broken"] = ""
    MODE["redirected"] = 0


def _config() -> dict[str, object]:
    return {
        "data": {
            "brightness": {"day": STATE["day"], "night": 20, "night_start_hour": 22, "night_end_hour": 7},
            "theme": {"pack": STATE["pack"], "scheme": STATE["scheme"]},
            "theme_packs": PACKS,
            "config_version": f"v{STATE['version']}",
        }
    }


def _valid(body: object) -> bool:
    if not isinstance(body, dict) or not body or set(body) - {"brightness", "theme"}:
        return False
    bright = body.get("brightness", {})
    for v in bright.values():
        if type(v) is not int or not 0 <= v <= 100:
            return False
    theme = body.get("theme", {})
    return "pack" not in theme or theme["pack"] in PACKS


class Dev(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, status: int, payload: object) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.headers.get("Authorization") != "Bearer " + KEY:
            self._send(401, {})
            return
        self._send(200, _config())

    def do_PATCH(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"null")
        if MODE["broken"] == "redirect":
            MODE["redirected"] += 1
            self.send_response(307)
            self.send_header("Location", "http://127.0.0.2:18014" + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.headers.get("Authorization") != "Bearer " + KEY or not _valid(body):
            self._send(422, {})
            return
        if MODE["broken"] != "no-save":
            STATE["day"] = body.get("brightness", {}).get("day", STATE["day"])
            STATE["pack"] = body.get("theme", {}).get("pack", STATE["pack"])
            STATE["scheme"] = body.get("theme", {}).get("scheme", STATE["scheme"])
        if MODE["broken"] != "no-version":
            STATE["version"] = int(str(STATE["version"])) + 1
        self._send(200, _config())


def run(work: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, TOOL, "settings", "http://127.0.0.1:18013", os.path.join(work, "key")],
        capture_output=True,
        text=True,
        timeout=60,
    )


def main() -> int:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 18013), Dev)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    failures = 0

    def expect(ok: bool, what: str) -> None:
        nonlocal failures
        if not ok:
            print("FAIL " + what)
            failures += 1

    with tempfile.TemporaryDirectory() as work:
        with open(os.path.join(work, "key"), "w") as f:
            f.write(KEY)
        with open(os.path.join(work, "key.id"), "w") as f:
            f.write("0b6c1f2e-0000-4000-8000-000000000001")

        _reset()
        done = run(work)
        expect(done.returncode == 0, f"a server that keeps the contract passes (exit {done.returncode}):\n{done.stdout}")
        expect((STATE["day"], STATE["pack"], STATE["scheme"]) == (80, "ember", "dark"), "the settings are put back")
        expect(KEY not in done.stdout + done.stderr, "the key is never printed")

        for broken in ("no-save", "no-version"):
            _reset()
            MODE["broken"] = broken
            done = run(work)
            expect(done.returncode == 1, f"a server with {broken} fails the check (exit {done.returncode})")
            expect((STATE["day"], STATE["pack"], STATE["scheme"]) == (80, "ember", "dark"),
                   f"with {broken}, the settings are put back")

        _reset()
        MODE["broken"] = "redirect"
        done = run(work)
        expect(done.returncode == 1, "a save that redirects fails the check")
        expect(KEY not in done.stdout + done.stderr, "a redirect prints no key")
    server.shutdown()
    if failures:
        print(f"dev_settings: {failures} failure(s)")
        return 1
    print("dev_settings: all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
