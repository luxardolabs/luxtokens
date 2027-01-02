#!/usr/bin/env bash
# `make screens`: this checkout's web pages, rendered at the widths docs/DESIGN.md §13 names and
# checked by scripts/screens/screens.js. A throwaway stack of its own (this checkout's image, a
# database of its own, an internal network, every name carrying this run's id) holds dev's last DAYS
# days of usage, copied read-only and moved forward to end now, so Today has live figures. Nothing
# is left behind: the containers, the network, the image and the secrets go when it exits.
#
# With PICTURES=1 (`make docs-pictures`) the stack holds made-up usage instead (demo.py), so no
# picture shows anyone's usage, and pictures.js takes the docs' pictures of it. What the stack
# answers a display on that usage goes to ANSWERS_OUT, the display simulator's sample.
#
# Environment (the Makefile sets each): SCREENS_OUT (where the screenshots go), DAYS (0: no data),
# DEV_HOST, DB_IMAGE (the TimescaleDB image the stack runs), BROWSER_IMAGE (the pinned Playwright).
set -euo pipefail

out=${SCREENS_OUT:?}
days=${DAYS:?}
pictures=${PICTURES:-}
[ -n "$pictures" ] || dev_host=${DEV_HOST:?}
[ -z "$pictures" ] || answers_out=${ANSWERS_OUT:?}
db_image=${DB_IMAGE:?}
browser_image=${BROWSER_IMAGE:?}
case "$days" in ''|*[!0-9]*) echo "REFUSING: DAYS must be a whole number of days, 0 to 29"; exit 2 ;; esac
[ "$days" -le 29 ] || { echo "REFUSING: DAYS must be 0 to 29 (raw events are kept 30 days)"; exit 2; }

run="luxtokens-screens-$$"
# The made-up servers influx.py answers for; one shares its first label with no other, one is long.
export SERVERS="build-01.example build-02.example db-primary.example gpu-east.example homelab.example laptop.example media.example nas.example storage-archive-west.example"
secrets=$(mktemp -d)
here=$(cd "$(dirname "$0")" && pwd)

cleanup() {
  # Every container of this run carries its label, the ones it waits on included.
  docker ps -aq --filter "label=$run" | xargs -r docker rm -f >/dev/null 2>&1 || true
  docker network rm "$run" >/dev/null 2>&1 || true
  docker image rm "luxtokens:$run" >/dev/null 2>&1 || true
  rm -rf "$secrets"
}
trap cleanup EXIT
trap 'exit 130' HUP INT TERM

python3 - "$secrets" <<'PY'
import os, secrets, sys
from datetime import UTC, datetime
from zoneinfo import ZoneInfo
d = sys.argv[1]
os.umask(0o077)
db = secrets.token_urlsafe(16)
admin = secrets.token_urlsafe(16)
with open(f"{d}/env", "w") as f:
    f.write(
        "ENVIRONMENT=dev\n"
        f"DATABASE__URL=postgresql+asyncpg://luxtokens:{db}@db:5432/luxtokens\n"
        f"SECRET_KEY={secrets.token_urlsafe(32)}\n"
        f"OTLP__TOKEN={secrets.token_urlsafe(32)}\n"
        "INFLUX__URL=http://influx:8086\n"
        f"INFLUX__TOKEN={secrets.token_urlsafe(24)}\n"
        "INFLUX__TIMEOUT_MS=10000\n"
        "INFLUX__ORG=screens\n"
        f"METRIC_HOSTS={os.environ['SERVERS'].replace(' ', ',')}\n"
        "ALLOWED_HOSTS=localhost\n"
        "INITIAL_ADMIN_USERNAME=owner\n"
        f"INITIAL_ADMIN_PASSWORD={admin}\n"
    )
if os.environ.get("PICTURES"):
    with open(f"{d}/env") as f:
        kept = [x for x in f if not x.startswith(("INFLUX__", "METRIC_HOSTS"))]
    # The pictures are of a working afternoon, whenever they are taken: a zone where it is one.
    now = datetime.now(UTC)
    # A page names it, so each is a well-known city's.
    zones = ("Pacific/Auckland Australia/Sydney Asia/Tokyo Asia/Singapore Asia/Bangkok"
             " Asia/Karachi Asia/Dubai Europe/Istanbul Europe/Athens Europe/Berlin Europe/London"
             " America/Sao_Paulo America/Halifax America/New_York America/Chicago America/Denver"
             " America/Los_Angeles America/Anchorage Pacific/Honolulu").split()
    zone = min(zones, key=lambda z: abs(now.astimezone(ZoneInfo(z)).hour - 16))
    kept.append(f"DEFAULT_TIMEZONE={zone}\n")
    with open(f"{d}/env", "w") as f:
        f.writelines(kept)
with open(f"{d}/db", "w") as f:
    f.write(f"POSTGRES_DB=luxtokens\nPOSTGRES_USER=luxtokens\nPOSTGRES_PASSWORD={db}\n")
with open(f"{d}/password", "w") as f:
    f.write(admin)
PY

echo "building this checkout's image"
docker build -q --target production -t "luxtokens:$run" . >/dev/null
docker network create --internal "$run" >/dev/null
# The made-up usage begins before the day the app's own data does: this run's copy of the module
# that names that day names one a year earlier.
floor=()
if [ -n "$pictures" ]; then
  module=app/services/core/usage_core_service.py
  sed 's/^DATA_FLOOR = datetime(2026,/DATA_FLOOR = datetime(2025,/' "$module" > "$secrets/module.py"
  cmp -s "$module" "$secrets/module.py" && { echo "REFUSING: DATA_FLOOR is not where the pictures expect it"; exit 1; }
  chmod 644 "$secrets/module.py"
  floor=(-v "$secrets/module.py:/app/$module:ro")
fi
# Its data is on disk, inside the container, and goes with it: a week of usage outgrows memory. The
# image declares a volume at /var/lib/postgresql; an empty tmpfs there keeps one from being made.
docker run --label "$run" -d --name "$run-db" --network "$run" --network-alias db --memory 4g --cpus 2 \
  --env-file "$secrets/db" -e PGDATA=/pgdata --tmpfs /var/lib/postgresql:size=16m "$db_image" -c fsync=off -c synchronous_commit=off >/dev/null
for _ in $(seq 60); do
  docker exec "$run-db" pg_isready -q -h 127.0.0.1 -U luxtokens -d luxtokens && break
  sleep 2
done
docker exec "$run-db" pg_isready -q -h 127.0.0.1 -U luxtokens -d luxtokens
app_run() { docker run --label "$run" --rm -i --network "$run" --memory 2g --cpus 2 --env-file "$secrets/env" "$@"; }
app_run "luxtokens:$run" alembic upgrade head >/dev/null
# With data, two claimed displays, one with a report: Admin lists them, and that one's own page is
# rendered too. The pictures have the one, and Admin lands on its page. With none (DAYS=0), Admin's
# empty list of displays is rendered.
if [ "$days" -gt 0 ] || [ -n "$pictures" ]; then
  app_run "luxtokens:$run" python - ${pictures:-second} < "$here/display.py" > "$secrets/display"
fi

if [ -n "$pictures" ]; then
  # It stays, storing the open sessions' usage as its time comes, until this run ends.
  docker run --label "$run" -d --name "$run-demo" --network "$run" --memory 2g --cpus 2 --env-file "$secrets/env" \
    -e PYTHONPATH=/app -v "$here/demo.py:/demo.py:ro" -v "$here/shape.json:/shape.json:ro" \
    "luxtokens:$run" python /demo.py /shape.json >/dev/null
  until docker logs "$run-demo" 2>/dev/null | grep "^made up"; do
    [ "$(docker inspect -f '{{.State.Running}}' "$run-demo")" = true ] \
      || { docker logs "$run-demo" | tail -20; echo "the made-up usage was not stored"; exit 1; }
    sleep 2
  done
  # Up to now, so not today: a day once refreshed is read as it was then, and today still grows.
  docker exec "$run-db" psql -X -q -v ON_ERROR_STOP=1 -U luxtokens -d luxtokens \
    -c "CALL refresh_continuous_aggregate('claude_event_daily', now() - interval '130 days', now())"
elif [ "$days" -gt 0 ]; then
  echo "copying dev's last $days days of usage (read-only on dev)"
  for table in claude_metric claude_event; do
    app_run "luxtokens:$run" python -m app.scripts.dev_sync export-sql --table "$table" --days "$days" < /dev/null \
      | ssh -o BatchMode=yes "$dev_host" docker exec -i -e PGOPTIONS=-cdefault_transaction_read_only=on luxtokens_db psql -X -q -v ON_ERROR_STOP=1 -U luxtokens -d luxtokens \
      | app_run -e DATABASE__COMMAND_TIMEOUT=1800 "luxtokens:$run" python -m app.scripts.dev_sync import --table "$table" --days "$days"
  done
  docker exec -i "$run-db" psql -X -q -v ON_ERROR_STOP=1 -v days="$days" -U luxtokens -d luxtokens < "$here/shift.sql"
fi

# The servers' processor and memory: a stand-in InfluxDB (the pictures' stack has none).
if [ -z "$pictures" ]; then
  # shellcheck disable=SC2086 # one argument per server
  docker run --label "$run" -d --name "$run-influx" --network "$run" --network-alias influx --memory 256m --cpus 1 \
    -v "$here/influx.py:/influx.py:ro" --entrypoint python "luxtokens:$run" -I -u /influx.py $SERVERS >/dev/null
fi
docker run --label "$run" -d --name "$run-app" --network "$run" --memory 2g --cpus 2 --env-file "$secrets/env" "${floor[@]}" "luxtokens:$run" >/dev/null
for _ in $(seq 60); do
  docker exec "$run-app" python -I -S /app/scripts/healthcheck.py http /health/live >/dev/null 2>&1 && break
  sleep 2
done
docker exec "$run-app" python -I -S /app/scripts/healthcheck.py http /health/live >/dev/null

if [ -n "$pictures" ]; then
  # The display's answers, and the TRENDS choices its pictures show beside one button at a time.
  tooling=$here/../../firmware/d1001/tooling
  mkdir -p "$secrets/answers" "$answers_out"
  sed -n 1p "$secrets/display" > "$secrets/key.id"
  sed -n 2p "$secrets/display" > "$secrets/key"
  docker run --label "$run" --rm --network "container:$run-app" --user "$(id -u):$(id -g)" --entrypoint python \
    -v "$tooling:/tooling:ro" -v "$secrets:/s" "luxtokens:$run" -I /tooling/dev_display.py answers \
    http://localhost:8000 /s/key /s/answers all,usd,month,parts 90d,usd,week,repo \
    30d,tokens,week,model 30d,sessions,day,host 7d,sessions,day,parts
  zone=$(sed -n 's/^DEFAULT_TIMEZONE=//p' "$secrets/env")
  ahead=$(python3 -c 'import sys; from datetime import datetime; from zoneinfo import ZoneInfo
print(round(datetime.now(ZoneInfo(sys.argv[1])).utcoffset().total_seconds() / 60))' "$zone")
  python3 -I "$tooling/sample_answers.py" "$secrets/answers" "$ahead" "$answers_out"
fi

mkdir -p "$out"
script=screens.js
[ -z "$pictures" ] || script=pictures.js
echo "rendering the pages into $out ($script)"
docker run --label "$run" --rm --network "container:$run-app" --ipc host --memory 2g --cpus 2 \
  -v "$here:/screens:ro" -v "$secrets/password:/password:ro" -v "$(cd "$out" && pwd):/out" \
  "$browser_image" node "/screens/$script" /out /password
