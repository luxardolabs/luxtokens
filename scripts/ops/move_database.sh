#!/usr/bin/env bash
# Move luxtokens' database from its own image (Debian) to the public TimescaleDB image (Alpine), by
# dump and restore into a new volume. The two order text differently, so the data is never used
# under the other image: every index is built anew. The old volume is only read, and is kept.
#
#   DOCKER_HOST=ssh://<node> bash scripts/ops/move_database.sh check   changes nothing
#   DOCKER_HOST=ssh://<node> bash scripts/ops/move_database.sh move    stops the app and moves the data
#
# The copy is made in a directory the database never opens, and is put in place by one rename after
# every count is found the same. After `move` the app stays stopped and the old database's container is
# gone (its volume stays), so the deploy's migration runs on the new one: deploy the release whose
# compose.yml names the new volume. A move that fails removes what it made and starts the app again on
# the old database, or says what is left when it cannot reach the node.
set -euo pipefail

OLD=luxtokens_db
APP=luxtokens_app
NEW=luxtokens_db_move
VOLUME=luxtokens_timescaledb
NETWORK=luxtokens_backend
# compose.yml's image: the TimescaleDB version of the old one, as a dump restores only into its own.
IMAGE=timescale/timescaledb:2.32.2-pg18
VERSION=2.32.2
ROOT=/var/lib/postgresql
COPY=$ROOT/moving
DUMP=$ROOT/move.dump
# Written beside the finished database by this script alone.
MOVED=$ROOT/moved
# The rollup's days before this one are compared: a later one can still change.
SETTLED=$(date -u -d "2 days ago" +%F)

say() { printf '%s  %s\n' "$(date +%T)" "$*" 2> /dev/null || true; }
refuse() { say "REFUSING: $*"; exit 2; }
sql() { local container=$1; shift; docker exec -i "$container" psql -X -q -v ON_ERROR_STOP=1 -U luxtokens -d luxtokens -tA "$@"; }

# What must be the same on both sides: every table's rows, the rollup's settled days, the chunks, the
# jobs. Each sum of hashes is the same in any order.
facts() {
  local table tables
  tables=$(sql "$1" -c "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename COLLATE \"C\"")
  for table in $tables; do
    sql "$1" -c "SET timezone = 'UTC'" \
      -c "SELECT '$table', count(*), sum(hashtextextended(t::text, 0)) FROM $table t"
  done
  sql "$1" -v settled="$SETTLED" <<'SQL'
SET timezone = 'UTC';
SELECT 'claude_event_daily', count(*), sum(n), sum(hashtextextended(d::text, 0)) FROM claude_event_daily d
  WHERE day < :'settled';
SELECT 'chunks', count(*), count(*) FILTER (WHERE is_compressed) FROM timescaledb_information.chunks;
SELECT 'job', proc_name, hypertable_name, schedule_interval, config - 'mat_hypertable_id' - 'hypertable_id'
  FROM timescaledb_information.jobs WHERE job_id >= 1000 ORDER BY proc_name COLLATE "C", hypertable_name COLLATE "C";
SQL
}

start_new() {
  # No background worker: a job must not change the copy before it is compared.
  docker run -d --name "$NEW" --network "$NETWORK" -v "$VOLUME":"$ROOT" -e PGDATA="$COPY" \
    -e NO_TS_TUNE=true -e POSTGRES_DB=luxtokens -e POSTGRES_USER=luxtokens -e POSTGRES_PASSWORD \
    "$IMAGE" postgres -c timescaledb.telemetry_level=off -c timescaledb.max_background_workers=0 > /dev/null
  for _ in $(seq 90); do
    docker exec "$NEW" pg_isready -q -h 127.0.0.1 -U luxtokens -d luxtokens && return 0
    sleep 1
  done
  docker logs --tail 20 "$NEW"
  return 1
}

check() {
  docker version > /dev/null || refuse "no answer from Docker"
  local version roles settings size free found
  if docker container inspect "$NEW" > /dev/null 2>&1; then
    refuse "a move was cut off, do not deploy: \`docker rm -f $NEW; docker volume rm $VOLUME\`, \`docker restart $OLD\`, \`docker start $APP\`, then run this again"
  fi
  if docker volume inspect "$VOLUME" > /dev/null 2>&1; then
    found=$(docker run --rm --network none -v "$VOLUME":"$ROOT":ro --entrypoint sh "$IMAGE" \
      -c "if [ ! -s $ROOT/18/docker/PG_VERSION ]; then echo cut; elif [ -e $MOVED ]; then echo moved; else echo other; fi") \
      || refuse "the volume $VOLUME exists and could not be read: run this again"
    case "$found" in
      moved)
        case "$(docker inspect -f '{{range .Mounts}}{{.Name}} {{end}}' "$OLD" 2> /dev/null)" in
          '') refuse "the move is done: deploy" ;;
          *"$VOLUME"*) refuse "the move is done, and deployed" ;;
        esac
        # A deploy would migrate the old database, and serve a copy that misses what it recorded since.
        [ "$(docker inspect -f '{{.State.Running}}' "$APP" 2> /dev/null)" != true ] \
          || refuse "the app has run on the old database since the move, do not deploy: \`docker volume rm $VOLUME\`, then run this again"
        refuse "the move is done, but the old database's container is still there. If the app has not run since: \`docker rm -f $OLD\`, then deploy. If it has: \`docker volume rm $VOLUME\`, \`docker restart $OLD\`, \`docker start $APP\`, then run this again"
        ;;
      cut) refuse "a move was cut off, do not deploy: \`docker volume rm $VOLUME\`, \`docker restart $OLD\`, \`docker start $APP\`, then run this again" ;;
      *) refuse "a deploy came before the move, and $VOLUME holds the new database it made: deploy the release before, \`docker volume rm $VOLUME\`, then run this again" ;;
    esac
  fi
  [ "$(docker inspect -f '{{.State.Running}}' "$OLD" 2> /dev/null)" = true ] || refuse "$OLD is not running"
  version=$(sql "$OLD" -c "SELECT extversion FROM pg_extension WHERE extname = 'timescaledb'")
  [ "$version" = "$VERSION" ] || refuse "$OLD runs TimescaleDB $version, and this script moves $VERSION"
  roles=$(sql "$OLD" -c "SELECT string_agg(rolname, ' ') FROM pg_roles WHERE rolcanlogin")
  [ "$roles" = luxtokens ] || refuse "the dump carries no roles, and there are others than luxtokens: $roles"
  settings=$(sql "$OLD" -c "SELECT count(*) FROM pg_db_role_setting")
  [ "$settings" = 0 ] || refuse "the dump carries no settings of a database or role, and there are $settings"
  size=$(sql "$OLD" -c "SELECT pg_database_size('luxtokens') / 1024")
  free=$(docker exec "$OLD" df -Pk "$ROOT" | awk 'NR == 2 {print $4}')
  [ "$free" -gt $((size * 3)) ] || refuse "$((free / 1024)) MB free, and the move needs three times the database's $((size / 1024)) MB"
  say "ready: $((size / 1024)) MB to move, $((free / 1024)) MB free"
}

undo() {
  local rc=$?
  trap - EXIT
  # From here nothing stops it: not a second Ctrl-C, a closed terminal or a closed pipe.
  trap '' INT TERM HUP PIPE
  set +e
  say "FAILED: the old database is as it was. Removing the copy and starting the app again"
  local left=yes
  for _ in $(seq 20); do
    docker rm -f "$NEW" > /dev/null 2>&1
    docker volume rm "$VOLUME" > /dev/null 2>&1
    if docker version > /dev/null 2>&1 && ! docker volume inspect "$VOLUME" > /dev/null 2>&1 \
      && ! docker container inspect "$NEW" > /dev/null 2>&1; then
      left=no
      break
    fi
    sleep 1
  done
  sql "$OLD" -c 'SELECT _timescaledb_functions.start_background_workers()' > /dev/null 2>&1 \
    || say "THE OLD DATABASE'S JOBS ARE STOPPED: run \`docker restart $OLD\`"
  if docker start "$APP" > /dev/null 2>&1; then
    say "the app is running again"
  else
    say "THE APP IS STILL STOPPED: run \`docker start $APP\`"
  fi
  [ "$left" = no ] || say "THE COPY IS STILL THERE, do not deploy: run \`docker rm -f $NEW; docker volume rm $VOLUME\`"
  exit "$rc"
}

move() {
  docker pull -q "$IMAGE" > /dev/null
  check
  POSTGRES_PASSWORD=$(docker exec "$OLD" printenv POSTGRES_PASSWORD)
  export POSTGRES_PASSWORD
  local began=$SECONDS before after
  trap undo EXIT
  trap 'exit 130' INT TERM HUP PIPE
  docker stop "$APP" > /dev/null
  say "the app is stopped"
  # No job changes the old database between the count and the dump.
  sql "$OLD" -c 'SELECT _timescaledb_functions.stop_background_workers()' > /dev/null
  before=$(facts "$OLD")
  say "counted the old database"
  docker volume create --label com.docker.compose.project=luxtokens \
    --label com.docker.compose.volume="$VOLUME" "$VOLUME" > /dev/null
  start_new
  # The password stays in the container's own environment.
  docker exec "$NEW" sh -c "PGPASSWORD=\$POSTGRES_PASSWORD pg_dump -h $OLD -U luxtokens -Fc -f $DUMP luxtokens"
  say "dumped: $(docker exec "$NEW" du -h "$DUMP" | cut -f1)"
  sql "$NEW" -c 'CREATE EXTENSION IF NOT EXISTS timescaledb' -c 'SELECT timescaledb_pre_restore()' > /dev/null
  docker exec "$NEW" pg_restore --exit-on-error -U luxtokens -d luxtokens "$DUMP"
  sql "$NEW" -c 'SELECT timescaledb_post_restore()' > /dev/null
  sql "$NEW" -c 'ANALYZE'
  say "restored"
  after=$(facts "$NEW")
  if [ "$before" != "$after" ]; then
    diff <(echo "$before") <(echo "$after") || true
    say "the new database is not the old one's copy"
    exit 1
  fi
  echo "$after"
  docker stop -t 60 "$NEW" > /dev/null
  docker rm "$NEW" > /dev/null
  docker run --rm --name "$NEW" --network none -v "$VOLUME":"$ROOT" --entrypoint sh "$IMAGE" \
    -ec "rm $DUMP; mkdir -p $ROOT/18; chown postgres:postgres $ROOT/18; touch $MOVED; sync; mv $COPY $ROOT/18/docker; sync"
  trap - EXIT
  trap '' INT TERM HUP PIPE
  # A deploy migrates the database that runs before it starts the new one.
  if ! { docker stop -t 60 "$OLD" && docker rm "$OLD"; } > /dev/null; then
    say "MOVED, BUT $OLD IS STILL THERE: run \`docker rm -f $OLD\` before the deploy"
    exit 1
  fi
  say "moved in $((SECONDS - began)) s: every count is the same. The app is still stopped: deploy now."
}

case "${1:-}" in
  check) check ;;
  move) move ;;
  *) refuse "say check or move" ;;
esac
