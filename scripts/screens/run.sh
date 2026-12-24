#!/usr/bin/env bash
# `make screens`: this checkout's web pages, rendered at the widths docs/DESIGN.md §13 names and
# checked by scripts/screens/screens.js. A throwaway stack of its own (this checkout's image, a
# database on tmpfs, an internal network, every name carrying this run's id) holds dev's last DAYS
# days of usage, copied read-only and moved forward to end now, so Today has live figures. Nothing
# is left behind: the containers, the network, the image and the secrets go when it exits.
#
# With PICTURES=1 (`make docs-pictures`) the stack holds a made-up month instead (demo.py), so no
# picture shows anyone's usage, and pictures.js takes the docs' pictures of it.
#
# Environment (the Makefile sets each): SCREENS_OUT (where the screenshots go), DAYS (0: no data),
# DEV_HOST, DB_IMAGE (the TimescaleDB image the stack runs), BROWSER_IMAGE (the pinned Playwright).
set -euo pipefail

out=${SCREENS_OUT:?}
days=${DAYS:?}
pictures=${PICTURES:-}
[ -n "$pictures" ] || dev_host=${DEV_HOST:?}
db_image=${DB_IMAGE:?}
browser_image=${BROWSER_IMAGE:?}
case "$days" in ''|*[!0-9]*) echo "REFUSING: DAYS must be a whole number of days, 0 to 29"; exit 2 ;; esac
[ "$days" -le 29 ] || { echo "REFUSING: DAYS must be 0 to 29 (raw events are kept 30 days)"; exit 2; }

run="luxtokens-screens-$$"
secrets=$(mktemp -d)
here=$(cd "$(dirname "$0")" && pwd)

cleanup() {
  docker rm -f "$run-app" "$run-db" >/dev/null 2>&1 || true
  docker network rm "$run" >/dev/null 2>&1 || true
  docker image rm "luxtokens:$run" >/dev/null 2>&1 || true
  rm -rf "$secrets"
}
trap cleanup EXIT
trap 'exit 130' HUP INT TERM

python3 - "$secrets" <<'PY'
import os, secrets, sys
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
        "INFLUX__URL=http://influx.invalid:8086\n"
        f"INFLUX__TOKEN={secrets.token_urlsafe(24)}\n"
        "INFLUX__TIMEOUT_MS=1000\n"
        "INFLUX__ORG=screens\n"
        "METRIC_HOSTS=host-a.example,host-b.example,host-c.example\n"
        "ALLOWED_HOSTS=localhost\n"
        "INITIAL_ADMIN_USERNAME=owner\n"
        f"INITIAL_ADMIN_PASSWORD={admin}\n"
    )
if os.environ.get("PICTURES"):
    with open(f"{d}/env") as f:
        kept = [x for x in f if not x.startswith(("INFLUX__", "METRIC_HOSTS"))]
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
docker run -d --name "$run-db" --network "$run" --network-alias db --memory 4g --cpus 2 \
  --env-file "$secrets/db" --tmpfs /var/lib/postgresql:size=8g "$db_image" >/dev/null
for _ in $(seq 60); do
  docker exec "$run-db" pg_isready -q -h 127.0.0.1 -U luxtokens -d luxtokens && break
  sleep 2
done
docker exec "$run-db" pg_isready -q -h 127.0.0.1 -U luxtokens -d luxtokens
app_run() { docker run --rm -i --network "$run" --memory 2g --cpus 2 --env-file "$secrets/env" "$@"; }
app_run "luxtokens:$run" alembic upgrade head >/dev/null
# With data, one claimed display with a report, so Admin lands on its page and that page is
# rendered too; with none (DAYS=0), Admin's empty list of displays is.
if [ "$days" -gt 0 ]; then
  app_run "luxtokens:$run" python - < "$here/display.py"
fi

if [ -n "$pictures" ]; then
  app_run "luxtokens:$run" python - < "$here/demo.py"
  docker exec "$run-db" psql -X -q -v ON_ERROR_STOP=1 -U luxtokens -d luxtokens \
    -c "CALL refresh_continuous_aggregate('claude_event_daily', now() - interval '29 days', now() + interval '1 day')"
elif [ "$days" -gt 0 ]; then
  echo "copying dev's last $days days of usage (read-only on dev)"
  for table in claude_metric claude_event; do
    app_run "luxtokens:$run" python -m app.scripts.dev_sync export-sql --table "$table" --days "$days" < /dev/null \
      | ssh -o BatchMode=yes "$dev_host" docker exec -i -e PGOPTIONS=-cdefault_transaction_read_only=on luxtokens_db psql -X -q -v ON_ERROR_STOP=1 -U luxtokens -d luxtokens \
      | app_run -e DATABASE__COMMAND_TIMEOUT=1800 "luxtokens:$run" python -m app.scripts.dev_sync import --table "$table" --days "$days"
  done
  docker exec -i "$run-db" psql -X -q -v ON_ERROR_STOP=1 -v days="$days" -U luxtokens -d luxtokens < "$here/shift.sql"
fi

docker run -d --name "$run-app" --network "$run" --memory 2g --cpus 2 --env-file "$secrets/env" "luxtokens:$run" >/dev/null
for _ in $(seq 60); do
  docker exec "$run-app" python -I -S /app/scripts/healthcheck.py http /health/live >/dev/null 2>&1 && break
  sleep 2
done
docker exec "$run-app" python -I -S /app/scripts/healthcheck.py http /health/live >/dev/null

mkdir -p "$out"
script=screens.js
[ -z "$pictures" ] || script=pictures.js
echo "rendering the pages into $out ($script)"
docker run --rm --network "container:$run-app" --ipc host --memory 2g --cpus 2 \
  -v "$here:/screens:ro" -v "$secrets/password:/password:ro" -v "$(cd "$out" && pwd):/out" \
  "$browser_image" node "/screens/$script" /out /password
