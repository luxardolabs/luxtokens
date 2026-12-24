"""tooling/dev_display.py `answers` never follows a redirect: the display key goes only to the server
named, as the firmware's http_request (follow_redirects: false), and an answer that redirects counts
as not 200. Two stub servers on the loopback: "dev" on 127.0.0.1 and "another host" on 127.0.0.2.
Run with `make unit`, from firmware/d1001.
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
REDIRECT = {"on": False}
SEEN_OTHER: list[str] = []
SEEN_DEV: list[str] = []


def _answer(handler: http.server.BaseHTTPRequestHandler, read_at: str) -> None:
    body = json.dumps({"data": {"read_at": read_at}}).encode()
    handler.send_response(200)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class Dev(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        SEEN_DEV.append(self.headers.get("Authorization", ""))
        if REDIRECT["on"]:
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.2:18012" + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        _answer(self, "2026-12-07T00:00:00Z")


class Other(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        SEEN_OTHER.append(self.headers.get("Authorization", ""))
        _answer(self, "from-other-host")


def run(work: str, redirect: bool) -> subprocess.CompletedProcess[str]:
    REDIRECT["on"] = redirect
    SEEN_OTHER.clear()
    SEEN_DEV.clear()
    out = os.path.join(work, "out-redirect" if redirect else "out-direct")
    return subprocess.run(
        [sys.executable, TOOL, "answers", "http://127.0.0.1:18011", os.path.join(work, "key"), out],
        capture_output=True,
        text=True,
        timeout=120,
    )


def main() -> int:
    for cls, addr in ((Dev, ("127.0.0.1", 18011)), (Other, ("127.0.0.2", 18012))):
        server = http.server.ThreadingHTTPServer(addr, cls)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    failures = 0

    def expect(ok: bool, what: str) -> None:
        nonlocal failures
        if not ok:
            print(f"FAIL {what}")
            failures += 1

    with tempfile.TemporaryDirectory() as work:
        with open(os.path.join(work, "key"), "w") as f:
            f.write(KEY)
        with open(os.path.join(work, "key.id"), "w") as f:
            f.write("11111111-2222-3333-4444-555555555555")

        direct = run(work, redirect=False)
        expect(direct.returncode == 0, "dev answering itself: every answer 200")
        expect(bool(SEEN_DEV) and all(h == "Bearer " + KEY for h in SEEN_DEV), "dev is sent the key")
        expect(KEY not in direct.stdout + direct.stderr, "the key is never printed")

        redirected = run(work, redirect=True)
        expect(not SEEN_OTHER, f"a redirect sends nothing to the other host (it got {len(SEEN_OTHER)} requests)")
        expect(redirected.returncode != 0, "an answer that redirects is not 200: the run fails")
        expect("from-other-host" not in redirected.stdout, "another host's answer is never reported as dev's")
        expect(KEY not in redirected.stdout + redirected.stderr, "the key is never printed")

        # A key file holding more than the key: refused by name, and what it holds is never printed.
        for label, held in (("a second line", KEY + "\nnote"), ("a character no header takes", KEY + "\u2026"), ("nothing", "")):
            with open(os.path.join(work, "key"), "w", encoding="utf-8") as f:
                f.write(held)
            for command in (["answers", "http://127.0.0.1:18011", os.path.join(work, "key"), os.path.join(work, "o")],
                            ["settings", "http://127.0.0.1:18011", os.path.join(work, "key")]):
                bad = subprocess.run([sys.executable, TOOL, *command], capture_output=True, text=True, timeout=60)
                expect(bad.returncode != 0 and "REFUSING" in bad.stderr, f"{command[0]}: a key file with {label} is refused")
                expect(KEY not in bad.stdout + bad.stderr, f"{command[0]}: the key is not printed ({label})")

    if failures:
        print(f"test_dev_display: {failures} failure(s)")
        return 1
    print("dev_display: all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
