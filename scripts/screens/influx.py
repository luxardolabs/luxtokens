"""A stand-in for InfluxDB, for `make screens` alone: it answers the app's three host queries (CPU,
memory, latest sizes) with made-up servers, so the Servers page and Today's servers are drawn. Each
server's use is drawn from its name, so a run looks like the last. Served inside the throwaway
stack's network; standard library only.

    python influx.py <host>...
"""

import json
import math
import re
import sys
import zlib
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GIB = 1024**3
# The last server named has been off for this long.
OFF_FOR = timedelta(hours=2)
HOSTS = sys.argv[1:]


def use(host: str, what: str, at: datetime) -> float:
    """A percent for this server and figure at this time: a slow wave around a level of its own."""
    seed = zlib.crc32(f"{host} {what}".encode())
    level = 8 + seed % 55
    turn = at.timestamp() / (1800 + seed % 5400) * 2 * math.pi
    return max(level + level * 0.45 * math.sin(turn + seed % 7), 0.5)


def series(flux: str) -> list[tuple[str, str, str, datetime, float]]:
    """(host, measurement, field, time, value) rows, as the query asks for them."""
    now = datetime.now(UTC)
    until = {h: now - (OFF_FOR if h == HOSTS[-1] else timedelta()) for h in HOSTS}
    sizes = {h: 2 ** (4 + zlib.crc32(h.encode()) % 4) * GIB for h in HOSTS}
    if "last()" in flux:
        rows: list[tuple[str, str, str, datetime, float]] = []
        for h in HOSTS:
            at, size = until[h], float(sizes[h])
            rows += [
                (h, "cpu", "usage_user", at, use(h, "usage_user", at)),
                (h, "system", "n_cpus", at, size / GIB / 2),
                (h, "mem", "total", at, size),
                (h, "mem", "used", at, size * use(h, "used_percent", at) / 100),
            ]
        return rows
    found = re.search(r"start: ([0-9T:.-]+Z)", flux)
    every = re.search(r"every: (\d+)s", flux)
    if found is None or every is None:
        raise ValueError("not a query this stand-in knows")
    begin, step = datetime.fromisoformat(found[1]), timedelta(seconds=int(every[1]))
    times = [begin + step * i for i in range(1, math.ceil((now - begin) / step) + 1)]
    fields = (
        [
            ("cpu", f, k)
            for f, k in (
                ("usage_user", 1),
                ("usage_system", 0.3),
                ("usage_iowait", 0.1),
            )
        ]
        if "usage_iowait" in flux
        else [
            ("mem", "used_percent", 1),
            ("mem", "cached", 0),
            ("swap", "used_percent", 0.3),
        ]
    )
    return [
        (h, m, f, min(t, now), sizes[h] * 0.2 if f == "cached" else use(h, f, t) * k)
        for h in HOSTS
        for m, f, k in fields
        for t in times
        if min(t, now) <= until[h]
    ]


def answer(flux: str) -> str:
    """The rows as InfluxDB's annotated CSV, one table."""
    head = (
        "#datatype,string,long,dateTime:RFC3339Nano,double,string,string,string\r\n"
        "#group,false,false,false,false,true,true,true\r\n"
        "#default,_result,,,,,,\r\n"
        ",result,table,_time,_value,_field,_measurement,host\r\n"
    )
    return head + "".join(
        f",,0,{at.strftime('%Y-%m-%dT%H:%M:%S.%fZ')},{value},{field},{measurement},{host}\r\n"
        for host, measurement, field, at, value in series(flux)
    )


class Stand(BaseHTTPRequestHandler):
    def _send(self, status: int, body: str) -> None:
        self.send_response(status)
        self.send_header("X-Influxdb-Version", "v2.7.12")
        self.send_header("Content-Type", "text/csv")
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self) -> None:
        self._send(200, "")

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._send(200, answer(asked["query"]))

    def log_message(self, format: str, *args: object) -> None:
        """Quiet: the run's output is the pages' findings."""


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8086), Stand).serve_forever()
