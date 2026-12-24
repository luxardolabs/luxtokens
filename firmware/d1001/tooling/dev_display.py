"""The test display on dev (LUXTOKENS-97): register it, and fetch every answer a display reads.

    python3 tooling/dev_display.py register <api> <key file> <mac> <build>
    python3 tooling/dev_display.py answers <api> <key file> <out dir> [<range,measure,group,stack> ...]
    python3 tooling/dev_display.py settings <api> <key file>

`register` makes a display on dev as a real one does (docs/API.md "Devices": POST
/api/v1/devices/register) and writes its API key, and nothing else, to <key file> (mode 0600) and
its device id to <key file>.id. It prints the device id and the claim code an admin enters at
Admin -> Displays on dev; the key is never printed. It refuses when <key file> exists: registering
the same MAC again after the claim leaves the new key pending.

`answers` GETs, with that key, every answer the firmware reads (its config, and /usage/* with each
choice the pages' buttons send, one button at a time, and the TRENDS choices named) into
<out dir>/<name>.json, and prints one line per answer: its
HTTP status and `read_at`, so a dev whose data is old shows as old. It fails when any answer is not
200. The key goes only into the Authorization header.

`settings` checks the gear panel's save (docs/API.md, PATCH /api/v1/devices/{id}/settings) as the
display sends it: it saves a day level one step from the display's own and the other scheme, checks
the answer and a fresh GET /config both carry them with config_version moved, checks the server
refuses a level that is not a whole number, an unknown pack, an unknown field and an empty body
(422), then saves the display's own settings back and checks they hold. It prints one line per step
and fails on the first that does not hold, after putting the settings back.
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

# The firmware's own choices (trends_view.h, breakdown_view.h, host_view.h, big_cards.h,
# requests_view.h), so every answer a button can ask for is fetched.
RANGES = ["7d", "30d", "90d", "mtd", "last-month", "all"]
MEASURES = ["usd", "tokens", "sessions"]
GROUPS = ["day", "week", "month"]
STACKS = ["parts", "model", "repo", "host", "user"]
BREAKDOWN_DIMS = ["repo", "host", "model", "skill", "mcp", "effort", "user"]
HOST_SPANS = ["1h", "3h", "6h", "12h", "24h"]
MONTH_QUERY = "range=30d&measure=usd&group=day&stack=parts"
REQUESTS_MAX = 21
TIMEOUT = 30


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: urllib keeps the Authorization header on the new host, so a 3xx
    would carry the display's key there (the firmware's http_request has follow_redirects: false
    for the same reason). The 3xx is answered as an HTTPError, a status that is not 200."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _request(url: str, key: str | None = None, body: object = None, method: str | None = None) -> tuple[int, bytes]:
    headers = {"Accept": "application/json"}
    data = None
    if key is not None:
        headers["Authorization"] = "Bearer " + key
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    verb = method or ("POST" if body is not None else "GET")
    req = urllib.request.Request(url, data=data, headers=headers, method=verb)
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def read_key(key_file: str) -> str | None:
    """The key file's key. None, saying so and never what the file holds, when that is not one token
    of plain characters: sent as a header it would raise an error that prints it."""
    with open(key_file, encoding="utf-8", errors="replace") as f:
        key = f.read().strip()
    if key and key.isascii() and key.isprintable() and " " not in key:
        return key
    print(f"REFUSING: {key_file} does not hold one API key and nothing else", file=sys.stderr)
    return None


def register(api: str, key_file: str, mac: str, build: str) -> int:
    if os.path.exists(key_file):
        print(f"REFUSING: {key_file} exists: this machine already has the test display's key", file=sys.stderr)
        return 2
    status, raw = _request(
        api + "/api/v1/devices/register",
        body={"mac_address": mac, "hardware_model": "d1001", "firmware_version": build},
    )
    if status != 201:
        print(f"register answered HTTP {status}", file=sys.stderr)
        return 1
    data = json.loads(raw)
    data = data.get("data", data)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data["api_key"])
    with open(key_file + ".id", "w") as f:
        f.write(str(data["device_id"]))
    print(f"registered test display {data['device_id']} on {api}")
    print(f"claim code: {data['claim_code']}  (Admin -> Displays on dev; name it e2e-test, give it every screen)")
    return 0


def _answers(also: list[str]) -> list[tuple[str, str]]:
    """(file name, path and query) for every answer the firmware reads, `also` more TRENDS choices."""
    out = [
        ("overview", "/api/v1/usage/overview"),
        ("today", "/api/v1/usage/today"),
        ("sessions", "/api/v1/usage/sessions"),
        ("requests", f"/api/v1/usage/requests?limit={REQUESTS_MAX}"),
        ("month", "/api/v1/usage/trends?" + MONTH_QUERY),
        ("insights", "/api/v1/usage/insights"),
    ]
    out += [(f"breakdown-{d}", f"/api/v1/usage/breakdown?by={d}") for d in BREAKDOWN_DIMS]
    out += [(f"hosts-{s}", f"/api/v1/usage/hosts?span={s}") for s in HOST_SPANS]
    base = {"range": "30d", "measure": "usd", "group": "day", "stack": "parts"}
    choices = [
        dict(base, **{field: v})
        for field, values in (("range", RANGES), ("measure", MEASURES), ("group", GROUPS), ("stack", STACKS))
        for v in values
    ]
    choices += [dict(zip(base, choice.split(","), strict=True)) for choice in also]
    trends = {"trends-" + "-".join(q.values()): q for q in choices}
    return out + [(name, "/api/v1/usage/trends?" + urllib.parse.urlencode(q)) for name, q in trends.items()]


def answers(api: str, key_file: str, out_dir: str, also: list[str]) -> int:
    key = read_key(key_file)
    if key is None:
        return 1
    with open(key_file + ".id") as f:
        device_id = f.read().strip()
    os.makedirs(out_dir, exist_ok=True)
    paths = [("config", f"/api/v1/devices/{urllib.parse.quote(device_id)}/config?firmware_version=e2e")]
    paths += _answers(also)
    failed = 0
    for name, path in paths:
        status, raw = _request(api + path, key=key)
        with open(os.path.join(out_dir, name + ".json"), "wb") as f:
            f.write(raw)
        read_at = ""
        try:
            body = json.loads(raw)
            read_at = str((body.get("data") or {}).get("read_at", "")) if isinstance(body, dict) else ""
        except ValueError:
            pass
        print(f"{status}  {name:<34} {len(raw):>7} B  read_at {read_at or '-'}")
        failed += status != 200
    print(f"{failed} of {len(paths)} answers not 200; saved in {out_dir}")
    return 1 if failed else 0


def _data(raw: bytes) -> dict[str, object]:
    try:
        body = json.loads(raw)
    except ValueError:
        return {}
    data = body.get("data") if isinstance(body, dict) else None
    return data if isinstance(data, dict) else {}


def _look(data: dict[str, object]) -> tuple[object, object, object, object]:
    """(day level, pack, scheme, config_version) of a config answer's data."""
    bright = data.get("brightness") if isinstance(data.get("brightness"), dict) else {}
    theme = data.get("theme") if isinstance(data.get("theme"), dict) else {}
    assert isinstance(bright, dict) and isinstance(theme, dict)
    return bright.get("day"), theme.get("pack"), theme.get("scheme"), data.get("config_version")


def settings(api: str, key_file: str) -> int:
    key = read_key(key_file)
    if key is None:
        return 1
    with open(key_file + ".id") as f:
        device_id = f.read().strip()
    dev = urllib.parse.quote(device_id)
    config_url = f"{api}/api/v1/devices/{dev}/config?firmware_version=e2e"
    settings_url = f"{api}/api/v1/devices/{dev}/settings"

    status, raw = _request(config_url, key=key)
    if status != 200:
        print(f"FAIL GET /config answered {status}")
        return 1
    start = _data(raw)
    day, pack, scheme, version = _look(start)
    packs = start.get("theme_packs")
    print(f"config: day {day}, theme {pack} {scheme}, {len(packs) if isinstance(packs, list) else 0} packs")
    if not isinstance(day, int) or not isinstance(pack, str) or scheme not in ("dark", "light"):
        print("FAIL the config's brightness or theme is not the shape docs/API.md pins")
        return 1
    if not isinstance(packs, list) or pack not in packs:
        print("FAIL theme_packs is missing or leaves out the display's own pack")
        return 1

    new_day = day + 1 if day < 100 else day - 1
    new_scheme = "light" if scheme == "dark" else "dark"
    original = {"brightness": {"day": day}, "theme": {"pack": pack, "scheme": scheme}}
    failures: list[str] = []

    def step(name: str, ok: bool) -> None:
        print(("ok   " if ok else "FAIL ") + name)
        if not ok:
            failures.append(name)

    try:
        status, raw = _request(settings_url, key=key, body={"brightness": {"day": new_day}, "theme": {"pack": pack, "scheme": new_scheme}}, method="PATCH")
        saved = _data(raw)
        step(f"PATCH a day level of {new_day} and the {new_scheme} scheme answers 200", status == 200)
        s_day, s_pack, s_scheme, s_version = _look(saved)
        step("the answer carries them", (s_day, s_pack, s_scheme) == (new_day, pack, new_scheme))
        step("the answer's config_version moved", s_version not in (None, version))
        status, raw = _request(config_url, key=key)
        r_day, r_pack, r_scheme, _ = _look(_data(raw))
        step("a fresh GET /config keeps them", status == 200 and (r_day, r_pack, r_scheme) == (new_day, pack, new_scheme))
        for name, body in (
            ("a level that is text", {"brightness": {"day": "50"}}),
            ("a level that is true", {"brightness": {"day": True}}),
            ("a level past 100", {"brightness": {"day": 101}}),
            ("an unknown pack", {"theme": {"pack": "no-such-pack", "scheme": "dark"}}),
            ("an unknown field", {"name": "renamed by a display"}),
            ("an empty body", {}),
        ):
            status, _ = _request(settings_url, key=key, body=body, method="PATCH")
            step(f"{name} is refused with 422 (got {status})", status == 422)
    finally:
        status, raw = _request(settings_url, key=key, body=original, method="PATCH")
        b_day, b_pack, b_scheme, _ = _look(_data(raw))
        step("the display's own settings are put back", status == 200 and (b_day, b_pack, b_scheme) == (day, pack, scheme))
    print(f"{len(failures)} step(s) failed")
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    if len(argv) == 6 and argv[1] == "register":
        return register(argv[2].rstrip("/"), argv[3], argv[4], argv[5])
    if len(argv) >= 5 and argv[1] == "answers":
        return answers(argv[2].rstrip("/"), argv[3], argv[4], argv[5:])
    if len(argv) == 4 and argv[1] == "settings":
        return settings(argv[2].rstrip("/"), argv[3])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
