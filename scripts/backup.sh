#!/bin/sh
# luxarch:backup asset v1 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit backup`.
# A production database's backup: dumped, encrypted, signed, sent to a locked bucket, read back, and
# restored once a day to prove it can be. Save as scripts/backup.sh; it runs in an image of its own
# beside the database, FROM the database's own image, so its pg_dump, pg_restore and server are the
# version the database runs. The Dockerfile, the service, the bucket and who makes each: luxarch --doc
# FLEET-BACKUP-STANDARD. Never edited: its settings are the service's `environment:`.
#
#   run             one round every BACKUP_INTERVAL seconds, for ever (the service's own start)
#   once            one round: dump, send, prove (once a day), send the files (once a day), rotate
#   health          0 while copies leave on time, a dump restored within two days, and somebody is told
#   list            every copy in the bucket: when the store received it (its own clock), and its key
#   fetch [KEY]     write a copy to standard output, still encrypted: KEY, or the newest dump, or the
#                   newest files archive (`fetch files`). Only a copy this service signed comes back
#   drill < DUMP    restore a decrypted dump into a throwaway server here, and set its row counts
#                   beside the live database's
#   accept db       the database lost most of its rows on purpose: judge the next proof on its own
#   accept files    the uploads lost most of their files on purpose: the same for the next archive
#
# Required: BACKUP_NAME (the app), PGHOST PGUSER PGPASSWORD PGDATABASE, BACKUP_S3_BUCKET,
# S3_ENDPOINT_URL, AWS_DEFAULT_REGION, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY; BACKUP_SIGNING_KEY,
# at least 32 characters; BACKUP_AGE_RECIPIENT, the public half of an age key pair whose private half
# is on no server; and BACKUP_HEARTBEAT_URL, a heartbeat's address in the fleet's monitor, sent a POST
# after each round, to /fail when it failed. Without that address copies still leave, and `health` is
# red: nobody would be told when they stop.
# Optional: BACKUP_FILES_DIR, a directory of uploaded files (mounted read-only) sent once a day;
# BACKUP_KEEP_HOURS (48), how long a dump stays on this server; BACKUP_INTERVAL (3600, at most a day);
# BACKUP_LOCK_DAYS (30), the bucket's lock, less only in a test bucket.
#
# A step that fails ends its round. Dumps on this server go only after a newer one left and, once a day,
# was proven. Nothing here deletes from the bucket, whose own rules expire a copy.
set -eu
umask 077
export HOME=/tmp AWS_EC2_METADATA_DISABLED=true AWS_MAX_ATTEMPTS=3
# aws-cli adds a CRC checksum to every upload, which not every S3 store takes: `send` gives the MD5 instead
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required AWS_RESPONSE_CHECKSUM_VALIDATION=when_required

# How the watching session knows ours; and a server whose client is gone ends its query within a second.
export PGAPPNAME=backup.sh PGOPTIONS="-c client_connection_check_interval=1000"

dir=${BACKUP_DIR:-/backups}
every=${BACKUP_INTERVAL:-3600}
keep=${BACKUP_KEEP_HOURS:-48}
lock_days=${BACKUP_LOCK_DAYS:-30}
store_vars="BACKUP_S3_BUCKET S3_ENDPOINT_URL AWS_DEFAULT_REGION AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY BACKUP_SIGNING_KEY"

die() { echo "backup: $*" >&2; exit 1; }
say() { echo "backup: $*"; }

need() {
  for name in "$@"; do
    eval "value=\${$name:-}"
    [ -n "$value" ] || die "$name is not set"
  done
  case ${BACKUP_NAME:-x} in *[!a-z0-9_-]*) die "BACKUP_NAME is lower-case letters, digits, - and _" ;; esac
  [ -z "${BACKUP_SIGNING_KEY:-}" ] || [ ${#BACKUP_SIGNING_KEY} -ge 32 ] || die "BACKUP_SIGNING_KEY is shorter than 32 characters"
}
for number in "$every" "$keep" "$lock_days"; do
  case $number in '' | *[!0-9]* | 0*) die "BACKUP_INTERVAL, BACKUP_KEEP_HOURS and BACKUP_LOCK_DAYS are whole numbers above 0" ;; esac
done
[ "$every" -le 86400 ] || die "BACKUP_INTERVAL is $every seconds: a database is copied at least once a day (86400)"
case $dir in /?*) ;; *) die "BACKUP_DIR is a directory of its own, written from /" ;; esac

# One at a time: a round and a person's drill share this disk. What a stopped one left behind goes
# then: the names this script gives its own work, directly in this directory and nowhere else.
only_one() {
  exec 9> "$dir/.lock"
  tries=360
  until flock -n 9; do
    [ "$tries" -gt 0 ] || die "another round or drill has held $dir for half an hour"
    [ "$tries" != 360 ] || echo "backup: another round or drill is running: waiting for it" >&2
    tries=$((tries - 1))
    sleep 5
  done
  find "$dir" -mindepth 1 -maxdepth 1 \
    \( -name '.work.*' -o -name '*.dump.part' -o -name '*.dump.age' -o -name '*.tar.age' \) -exec rm -rf {} +
}

# The disk is often the database's own, and a full one stops the database. A twentieth of it (at most
# 5 GB) stays free. Prints the KB free now and the KB that stay free.
disk() { df -Pk "$dir" | awk 'NR == 2 { spare = $2 / 20; if (spare > 5242880) spare = 5242880; printf "%d %d\n", $4, spare }'; }

# $1 KB are wanted for $2: refused unless they leave that much free.
room() {
  # shellcheck disable=SC2046  # two words, split on purpose
  set -- "$1" "$2" $(disk)
  [ "$3" -gt $(($1 + $4)) ] \
    || die "$2 wants $1 KB, and $dir has $3 KB free, of which $4 stay free for the database: not done, nothing deleted"
}

# One line of SQL: how many sessions of ours it ended, because another had waited a second for one.
# A migration, a TRUNCATE or TimescaleDB's own jobs wait for a dump to let a table go, and every read of
# that table waits behind them: the backup is what can be done again. The fleet's migration gives up a
# lock after two seconds, so a longer wait than that is never seen from it.
give_way() {
  tr '\n' ' ' << 'SQL'
with ours as materialized (
  select pid from pg_stat_activity where application_name = 'backup.sh' and usename = current_user and datname = current_database()
), late as materialized (
  select pid from pg_locks where not granted and waitstart < clock_timestamp() - interval '1 second' and pid not in (select pid from ours)
)
select count(pg_terminate_backend(pid)) from ours where exists (select from late, ours o where o.pid = any (pg_blocking_pids(late.pid)));
SQL
}

# Run the command after $1, and end all of it before what it writes reaches the KB that stay free, at the
# pace of the last look: how much a dump writes or restores, nothing says beforehand. With $1 `live` it
# reads the live database: it starts only once a session of its own watches for `give_way`, opened first
# because a server may have none left later, and ends when that one is lost.
guard() {
  mode=$1
  shift
  python3 -I -c '
import os, select, signal, subprocess as sub, sys, time
me, live, sql, *command = sys.argv[1:]
def disk(): return map(int, sub.check_output(["sh", me, "_disk"]).split())
def ended():
    try:
        watch.stdin.write(sql.encode() + b"\n")
        watch.stdin.flush()
        return int(watch.stdout.readline()) if select.select([watch.stdout], [], [], 5)[0] else None
    except (OSError, ValueError): return None
def stop(*_): sys.exit(1)
def reason():
    global free, asked
    before = free
    free, spare = disk()
    if 2 * free - before <= spare: return "it would have filled the disk"
    if live != "live" or time.monotonic() - asked < 0.5: return ""
    asked, gone = time.monotonic(), ended()
    if gone is None: return "the session that watches who waits for it was lost"
    return "another session had waited a second for a table: gave way to it" if gone else ""
if live == "live":
    watch = sub.Popen(["env", "PGAPPNAME=backup.sh watch", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], stdin=sub.PIPE, stdout=sub.PIPE)
    sql = "set statement_timeout = 4000; " + sql
    if ended() is None: sys.exit("backup: no session is left to watch who waits for the backup: no table was locked")
asked, free = time.monotonic(), next(disk())
signal.signal(signal.SIGTERM, stop)
job = sub.Popen(command, start_new_session=True)
try:
    while True:
        try: sys.exit(job.wait(0.25) and 1)
        except sub.TimeoutExpired: why = reason()
        if why: sys.exit("backup: stopped: " + why)
finally:
    for sign in signal.SIGTERM, signal.SIGKILL:
        if job.poll() is None:
            os.killpg(job.pid, sign)
            try: job.wait(60)
            except sub.TimeoutExpired: pass' "$0" "$mode" "$(give_way)" "$@"
}

# Tell the heartbeat ($1 is "" or /fail). One that cannot be told changes nothing here: its own clock
# runs out, and that is the alert. $1 ends the address's path: after a query it would be part of that.
beat() {
  [ -n "${BACKUP_HEARTBEAT_URL:-}" ] || return 0
  python3 -I -c 'import os, sys, urllib.parse as p, urllib.request as u
at = p.urlsplit(os.environ["BACKUP_HEARTBEAT_URL"])
at = at._replace(path=at.path.rstrip("/") + sys.argv[1] if sys.argv[1] else at.path).geturl()
# a redirect turns the POST into a GET, which tells the monitor nothing
sys.exit(u.urlopen(at, b"", 10).url != at)' "$1" \
    > /dev/null 2>&1 || echo "backup: the heartbeat could not be told: its address does not answer, or sends the call elsewhere" >&2
}

s3() { verb=$1; shift; aws s3api "$verb" --endpoint-url "$S3_ENDPOINT_URL" --bucket "$BACKUP_S3_BUCKET" "$@"; }

# What only a holder of BACKUP_SIGNING_KEY can write: that contents of this sha256 ($2) belong under
# this key ($1). Whoever holds the bucket's key alone can store an old copy again under a newer name.
sign() {
  python3 -I -c 'import hashlib, hmac, os, sys
print(hmac.new(os.environ["BACKUP_SIGNING_KEY"].encode(), " ".join(sys.argv[1:]).encode(), hashlib.sha256).hexdigest())' "$1" "$2"
}

# Store the encrypted file $1 as key $2, and read it back: its size, its MD5 as the store computed it,
# and the bucket's own lock, which no key can lift or shorten. This key sets no lock: one that could
# would lock what a thief uploads, for any length of time.
send() {
  size=$(wc -c < "$1" | tr -d ' ')
  [ "$size" -le 5368709120 ] || die "$2 is $size bytes, over the 5 GB one upload takes: see FLEET-BACKUP-STANDARD, 'A bigger database'"
  md5=$(md5sum "$1" | cut -d' ' -f1)
  sha=$(sha256sum "$1" | cut -d' ' -f1)
  signature=$(sign "$2" "$sha")
  # A store that locks what it is sent wants the MD5 with it, and refuses contents that are not of it.
  sum=$(python3 -I -c 'import base64, sys; print(base64.b64encode(bytes.fromhex(sys.argv[1])).decode())' "$md5")
  s3 put-object --key "$2" --body "$1" --content-type application/octet-stream --content-md5 "$sum" \
    --metadata "sha256=$sha,signature=$signature" > /dev/null || die "$2 was not stored: the store refused it, or did not answer"
  rm -f "$1"
  seen=$(s3 head-object --key "$2" --output text --query '[ContentLength,ETag,Metadata.sha256,ObjectLockMode,ObjectLockRetainUntilDate]')
  # shellcheck disable=SC2086  # five words, split on purpose
  set -- "$2" $seen
  [ "${2:-}" = "$size" ] && [ "${3:-}" = "\"$md5\"" ] && [ "${4:-}" = "$sha" ] \
    || die "$1 read back as size ${2:-none} md5 ${3:-none} sha256 ${4:-none}, not $size \"$md5\" $sha"
  least=$(date -u -d "@$(($(date +%s) + lock_days * 86400 - 3600))" +%Y-%m-%dT%H:%M:%S)
  [ "${5:-}" = COMPLIANCE ] && [ "$(printf '%s\n%s\n' "$least" "${6:-}" | sort | head -n 1)" = "$least" ] \
    || die "$1 is stored, but its lock reads '${5:-none}' until '${6:-none}', not COMPLIANCE for $lock_days days: the bucket's default lock is missing or shorter, or this key may not read it (s3:GetObjectRetention)"
  say "sent s3://$BACKUP_S3_BUCKET/$1 ($size bytes, locked until $6)"
}

live() { psql -X -q -At -v ON_ERROR_STOP=1 "$@"; }

# psql's text that prints `schema.table|rows`, exact, for every table; `totals` adds them up. It runs in a
# transaction, under Postgres 14 or later as all of this does. A partition or a TimescaleDB chunk is counted by itself, under its parent's name, and what
# that locked beside the table (its indexes) is let go after it: the server's room for locks is the app's.
# An index somebody rebuilds is not waited for as long as Postgres takes to look for a deadlock: the wait
# holds tables that a migration may want next, and Postgres would end the migration. The rows of a
# continuous aggregate are counted: once the raw ones are past their retention, it is the only copy.
count_sql() {
  cat << 'SQL'
set row_security = off;
select setting::int / 4 as patience from pg_settings where name = 'deadlock_timeout' \gset
set lock_timeout = :patience;
with recursive part(one, whole) as (
  select oid, oid from pg_class where relkind in ('r', 'p') and oid not in (select inhrelid from pg_inherits)
  union all select inhrelid, whole from part join pg_inherits on inhparent = one
)
select 'savepoint counted',
  format('select %L, count(*) from %s %s', translate(n.nspname || '.' || w.relname, '|', '/'), case when o.relhassubclass then 'only' end, o.oid::regclass),
  'rollback to counted', 'release counted'
from part join pg_class o on o.oid = one join pg_class w on w.oid = whole join pg_namespace n on n.oid = w.relnamespace
where o.relkind = 'r' and (n.nspname !~ '^(pg_|_timescaledb|timescaledb_|information_schema)' or w.relname ~ '^_materialized_hypertable_') \gexec
SQL
}

# One line a table in file $1, its parts added up, in one order.
totals() {
  awk -F'|' -v OFS='|' '{ rows[$1] += $2 } END { for (name in rows) print name, sprintf("%.0f", rows[name]) }' "$1" | sort > "$1.sum"
  mv "$1.sum" "$1"
}

# Dump the database into $1; with $2, also write there what every table held in the same snapshot, so
# the restored one has to match it to the row. Every table is locked against a TRUNCATE or a rewrite
# before the snapshot is taken: one that came between would leave its table empty in the dump. The locks
# are taken without waiting: a migration that holds one table and wants another would wait for us as we
# for it, and Postgres ends the one that looks first. pg_dump then finds every table free, unless one of
# those came after our lock and waits for it: it would wait for us, and pg_dump for it, so pg_dump asks
# for a second and no longer.
dump() {
  rm -f "$dir/.failed"
  {
    echo '\o /dev/null'
    echo "select set_config(name, '0', false) from pg_settings where name in ('statement_timeout', 'idle_in_transaction_session_timeout', 'transaction_timeout');"
    echo '\o'
    echo "select string_agg(format('%I.%I', nspname, relname), ', ') as tables from pg_class c join pg_namespace n on n.oid = relnamespace"
    echo "where relkind in ('r', 'p') and nspname !~ '^(pg_|information_schema)' \gset"
    echo 'begin transaction isolation level repeatable read, read only;'
    echo 'lock table :tables in access share mode nowait;'
    [ -z "$2" ] || count_sql
    echo 'select pg_export_snapshot() as snapshot \gset'
    echo '\setenv BACKUP_SNAPSHOT :snapshot'
    echo '\! pg_dump --format=custom --no-owner --lock-wait-timeout=1s --snapshot="$BACKUP_SNAPSHOT" -f "$BACKUP_DUMP" < /dev/null || : > "$BACKUP_FAILED"'
    echo 'commit;'
  } | BACKUP_DUMP="$1" BACKUP_FAILED="$dir/.failed" live -F'|' > "${2:-/dev/null}" || die "the database could not be dumped"
  [ ! -e "$dir/.failed" ] || die "pg_dump failed"
  [ -s "$1" ] || die "pg_dump wrote nothing"
  [ -z "$2" ] || totals "$2"
}

# 0 when the counts in $2 have lost most of what $1 held: over half of all rows, or of the tables that
# had any, or of one continuous aggregate, whose raw rows may be gone. A database emptied by mistake
# dumps and restores as well as a full one.
shrunk() {
  awk -F'|' 'NR == FNR { if ($2 > 0) { had[$1] = 1; rows[$1] = $2; tables++; before += $2 } next }
    $1 ~ /\._materialized_hypertable_/ && $2 * 2 < rows[$1] { rollup = 1 }
    $2 > 0 { after += $2; if ($1 in had) left++ }
    END { exit !(before > 0 && (after * 2 < before || left * 2 < tables || rollup)) }' "$1" "$2"
}

# The roles dump $1 names, one `create role` each: a policy's, and the owner of a TimescaleDB job. The
# dump of one database carries no role, and the live one may be gone.
roles() {
  { pg_restore --section=post-data -f - "$1" && pg_restore -a -t bgw_job -f - "$1"; } | python3 -I -c '
import re, sys
name = r"(?:\"(?:[^\"]|\"\")+\"|[^\s\",.]+)"
policy = re.compile(rf"CREATE POLICY {name} ON {name}\.{name}(?: AS RESTRICTIVE)?(?: FOR [A-Z]+)? TO ({name}(?:, {name})*)(?: USING | WITH CHECK |;)")
found, at = set(), None
for line in sys.stdin:
    if to := policy.match(line):
        found.update(re.findall(name, to[1]))
    elif line.startswith("COPY _timescaledb_") and " owner," in line:
        at = line.split("(")[1].split(", ").index("owner")
    elif line == "\\.\n":
        at = None
    elif at is not None:
        found.add(line.split("\t")[at])
for role in sorted({r[1:-1] if r[0] == "\"" else r for r in found} - {"public", "drill"}):
    if not role.startswith("pg_"): print(f"create role \"{role}\";")'
}

# Restore custom-format dump $1 into a throwaway server in this container, which listens on no
# network and runs no job, and write what every table holds to $2.
restore() {
  # The dump names its TimescaleDB's version, and only that one reads its catalog.
  timescale=$(pg_restore -a -n _timescaledb_catalog -t metadata -f - "$1" | awk '$1 == "timescaledb_version" { print $2 }')
  if [ -z "$timescale" ] && pg_restore -l "$1" | grep -q ' EXTENSION - timescaledb *$'; then
    timescale=$(live -c "select extversion from pg_extension where extname = 'timescaledb'") \
      || die "the dump does not say which TimescaleDB made it, and no live database answers"
  fi
  case $timescale in *[!A-Za-z0-9.-]*) die "the dump's TimescaleDB version is unreadable" ;; esac
  bytes=$(live -c 'select pg_database_size(current_database())' 2> /dev/null) || bytes=$(($(wc -c < "$1") * 3))
  room $((bytes / 1024 * 6 / 5 + 524288)) "restoring the dump"
  work=$(mktemp -d "$dir/.work.XXXXXX")
  trap 'pg_ctl -D "$work/data" -m immediate stop > /dev/null 2>&1 || :; rm -rf "$work"' EXIT
  trap 'exit 1' HUP INT TERM
  initdb -D "$work/data" -U drill --auth=trust --encoding=UTF8 > "$work/log" 2>&1 \
    || { cat "$work/log" >&2; die "the throwaway server was not made"; }
  {
    echo "listen_addresses = ''"
    echo "unix_socket_directories = '$work'"
    echo "fsync = off"
    echo "wal_level = minimal"
    echo "max_wal_senders = 0"
    echo "max_wal_size = '256MB'"
    echo "log_line_prefix = '%e|'"
    # an extension may need to be loaded at the start: what the live server loads, when it may be read
    loads=$(live -c "select setting from pg_settings where name = 'shared_preload_libraries'" 2> /dev/null || :)
    case $loads in '' | *[!A-Za-z0-9_,\ -]*) ;; *) echo "shared_preload_libraries = '$loads'" ;; esac
    # no retention or compression policy may change what is about to be counted
    [ -z "$timescale" ] || printf '%s\n' "timescaledb.max_background_workers = 0" "timescaledb.telemetry_level = off"
  } >> "$work/data/postgresql.conf"
  pg_ctl -D "$work/data" -l "$work/log" -w start > /dev/null \
    || { cat "$work/log" >&2; die "the throwaway server did not start"; }
  createdb -h "$work" -U drill drill
  there() { live -h "$work" -U drill -d drill "$@"; }
  roles "$1" | there
  if [ -n "$timescale" ]; then
    there -c "create extension timescaledb version '$timescale'" -c 'select timescaledb_pre_restore()' > /dev/null 2>&1 \
      || die "this image has no TimescaleDB $timescale, which made the dump: build the backup image FROM one that has it"
  fi
  # pg_restore's own words quote the row it stopped at, so what is shown is where, and which kind.
  pg_restore --exit-on-error --no-owner --no-privileges --no-subscriptions -h "$work" -U drill -d drill "$1" 2> "$work/errors" || {
    sed -n -e 's/^pg_restore: from TOC entry [0-9]*; [0-9]* [0-9]* /backup: could not restore: /p' \
      -e 's/^Command was: /backup: could not restore: /p' \
      -e 's/^pg_restore: error: COPY failed for table "\([A-Za-z0-9_]*\)".*/backup: could not restore: the rows of \1/p' "$work/errors" >&2
    sed -n 's/^\([0-9A-Z]\{5\}\)|\(ERROR\|FATAL\|PANIC\):.*/backup: SQLSTATE \1/p' "$work/log" | sort -u >&2
    die "the dump does not restore"
  }
  [ -z "$timescale" ] || there -c 'select timescaledb_post_restore()' > /dev/null
  { echo 'begin;'; count_sql; } | there -F'|' > "$2"
  totals "$2"
}

# Dump $1 restores, holds to the row what its snapshot did ($2), and has not lost most of what the
# last proven one held.
prove() {
  guard disk sh "$0" _restore "$1" "$2.restored" || die "the dump is not proven"
  if ! cmp -s "$2" "$2.restored"; then
    echo "table|dumped|restored" >&2
    awk -F'|' 'NR == FNR { had[$1] = $2; next }
      !($1 in had) || had[$1] != $2 { print $1 "|" $2 "|" (($1 in had) ? had[$1] : "none") }' "$2.restored" "$2" >&2
    die "the restored database is not the one that was dumped"
  fi
  awk -F'|' '{ rows += $2 } END { exit !(rows > 0) }' "$2" || die "the database holds no row: an empty one is no backup"
  if [ -s "$dir/proven.counts" ] && shrunk "$dir/proven.counts" "$2"; then
    die "the database has lost most of its rows, or of one continuous aggregate's, since the last proven dump: nothing is deleted here. If that was meant: backup.sh accept db"
  fi
  mv "$2" "$dir/proven.counts"
}

once() {
  # shellcheck disable=SC2086  # names, split on purpose
  need BACKUP_NAME PGHOST PGUSER PGPASSWORD PGDATABASE BACKUP_AGE_RECIPIENT $store_vars
  # age quotes a recipient it refuses: a private key pasted here must not reach the log
  case $BACKUP_AGE_RECIPIENT in
    *[!a-z0-9]*) die "BACKUP_AGE_RECIPIENT is not an age public key (age1...)" ;;
    age1*) ;;
    *) die "BACKUP_AGE_RECIPIENT is not an age public key (age1...)" ;;
  esac
  only_one
  began=$(date +%s)
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  today=$(date -u +%Y-%m-%d)
  file="$dir/$BACKUP_NAME-$stamp.dump"
  sealed="$dir/$BACKUP_NAME-$stamp.tar.age"
  # however the round ends, what it did not finish leaves the disk with it
  trap 'rm -f "$file.part" "$file.age" "$sealed"' EXIT
  trap 'exit 1' HUP INT TERM
  counts=
  [ "$(cat "$dir/proven" 2> /dev/null)" = "$today" ] || counts="$dir/.counts"
  # a dump and its encrypted copy: twice the last one and some, or the whole database for the first
  newest=$(find "$dir" -maxdepth 1 -name "$BACKUP_NAME-*.dump" | sort | tail -n 1)
  if [ -n "$newest" ]; then
    room $(($(du -k "$newest" | cut -f1) * 5 / 2)) "a dump"
  else
    bytes=$(live -c 'select pg_database_size(current_database())')
    room $((bytes / 1024)) "the first dump"
  fi
  for try in 1 2 3; do
    if [ "$try" -lt 3 ]; then
      guard live sh "$0" _dump "$file.part" "$counts" && break
    else
      # An app that empties a table all the time leaves no room for the locks: pg_dump alone waits its turn.
      # It holds the tables it has while it waits, so it gives up in a quarter of the time after which
      # Postgres looks for a deadlock: there are up to four such waits for the names of 8000 tables.
      patience=$(live -c "select setting::int / 4 from pg_settings where name = 'deadlock_timeout'") || die "the database does not answer"
      guard live pg_dump --format=custom --no-owner --lock-wait-timeout="$patience" -f "$file.part" && break
      die "no dump was made"
    fi
    rm -f "$file.part"
    say "the dump is tried again in a minute"
    sleep 60
  done
  mv "$file.part" "$file"
  # Sent before it is proven: a copy that fails its proof is worth more than none.
  guard disk age -r "$BACKUP_AGE_RECIPIENT" -o "$file.age" "$file"
  send "$file.age" "db/${file##*/}.age"
  echo "$began" > "$dir/sent"
  if [ "$try" = 3 ]; then
    recent proven 2880 || die "no dump could be counted, so none has been proven in two days"
    say "${file##*/} is not proven, because its tables could not be locked and counted: the next round tries again"
  elif [ -n "$counts" ]; then
    # told to stop, the subshell too waits for the throwaway server to be cleared away
    (trap 'exit 1' HUP INT TERM; prove "$file" "$counts")
    echo "$today" > "$dir/proven"
    say "${file##*/} restores, every table to the row"
  fi
  # Only now, with a new copy stored, and only this app's own dumps.
  find "$dir" -maxdepth 1 -name "$BACKUP_NAME-*.dump" -mmin +"$((keep * 60))" -exec rm -f {} +
  # Last, so that files that fail keep nothing of the database's from leaving, or from being cleared.
  [ -z "${BACKUP_FILES_DIR:-}" ] || [ "$(cat "$dir/files" 2> /dev/null)" = "$today" ] || files
}

files() {
  [ -d "$BACKUP_FILES_DIR" ] || die "BACKUP_FILES_DIR is no directory: $BACKUP_FILES_DIR"
  # A sparse file goes into the archive at its whole length, whatever it takes on its own disk.
  room "$(python3 -I -c 'import os, sys
def size(path):
    try: return os.lstat(path).st_size
    except OSError: return 0
print(sum(size(os.path.join(at, name)) + 1024 for at, _, names in os.walk(sys.argv[1]) for name in names) // 1024)' "$BACKUP_FILES_DIR")" "the files archive"
  rm -f "$dir/.held"
  guard disk sh "$0" _seal "$sealed" || die "the files archive was not made"
  [ -s "$dir/.held" ] \
    || die "files of BACKUP_FILES_DIR cannot be read by the backup's user ($(id -u)): see FLEET-BACKUP-STANDARD, 'Uploaded files'"
  held=$(cat "$dir/.held")
  [ "$held" -gt 0 ] || die "BACKUP_FILES_DIR holds no file: the wrong directory is mounted, or the files are gone"
  last=$(cat "$dir/files.count" 2> /dev/null || echo 0)
  [ $((held * 2)) -ge "$last" ] \
    || die "BACKUP_FILES_DIR has lost most of its files since the last archive ($last then, $held now): not sent. If that was meant: backup.sh accept files"
  send "$sealed" "files/${sealed##*/}"
  mv "$dir/.held" "$dir/files.count"
  echo "$today" > "$dir/files"
  say "that archive holds $held files"
}

# Directory $1 as a tar on standard output and, once it is whole, how many files it holds in $2. People
# upload meanwhile: a file that is gone when its turn comes is left out, one that grows or shrinks keeps
# the length it had. One this user may not read is named, and then there is no count: an archive without
# it would look whole.
archive() {
  python3 -I -c 'import os, stat, sys, tarfile
class Whole:
    def __init__(self, file): self.file = file
    def read(self, size): return self.file.read(size).ljust(size, b"\0")
top, count = sys.argv[1:]
held, shut = 0, []
def closed(error):
    if not isinstance(error, FileNotFoundError): shut.append(error.filename)
tar = tarfile.open(fileobj=sys.stdout.buffer, mode="w|", format=tarfile.GNU_FORMAT)
for at, dirs, names in os.walk(top, onerror=closed):
    for name in dirs + names:
        path = os.path.join(at, name)
        try:
            if stat.S_ISREG(os.lstat(path).st_mode):
                with open(path, "rb") as file:
                    entry = tar.gettarinfo(arcname=os.path.relpath(path, top), fileobj=file)
                    if not shut: tar.addfile(entry, Whole(file))
            else:
                entry = tar.gettarinfo(path, os.path.relpath(path, top))
                if entry and not shut: tar.addfile(entry)
        except FileNotFoundError: continue
        except PermissionError: shut.append(path); continue
        tar.members = []  # it remembers every entry, and there may be millions
        held += entry is not None and not entry.isdir()
tar.close()
for path in shut[:5]: print("backup: not readable:", ascii(path), file=sys.stderr)
if not shut: print(held, file=open(count, "w"))' "$1" "$2"
}

# `<when the store received it> <key> <version>`, newest key first and, under one key, oldest version
# first: a name stored over is a later version, and the first one is still there. Only names this
# service writes; $1 is a key or the start of one.
copies() {
  listed=$(s3 list-object-versions --prefix "$1" --output json) || die "the store did not answer: nothing is known of its copies"
  printf '%s\n' "$listed" | python3 -I -c '
import json, re, sys
name = re.compile(r"(db|files)/" + re.escape(sys.argv[1]) + r"-\d{8}T\d{6}Z\.(dump|tar)\.age")
rows = [v for v in (json.loads(sys.stdin.read() or "{}").get("Versions") or []) if name.fullmatch(v["Key"])]
rows.sort(key=lambda v: v["LastModified"])
rows.sort(key=lambda v: v["Key"], reverse=True)
for v in rows:
    print(v["LastModified"], v["Key"], v["VersionId"])
' "$BACKUP_NAME"
}

fetch() {
  case ${1:-} in '') from=db/$BACKUP_NAME- ;; files) from=files/$BACKUP_NAME- ;; *) from=$1 ;; esac
  only_one
  got=$(mktemp "$dir/.work.XXXXXX")
  trap 'rm -f "$got" "$got.list"' EXIT
  copies "$from" > "$got.list"
  while read -r at key version; do
    # Only an answer can say that a copy is not ours. Without one, an older copy would pass for the newest.
    seen=$(s3 head-object --key "$key" --version-id "$version" --output text --query '[Metadata.sha256,Metadata.signature,ContentLength]' < /dev/null) \
      || die "the store did not answer for $key: nothing fetched. Try again, or name another copy of \`list\`"
    read -r sha signature size << EOF
$seen
EOF
    if [ "$signature" = "$(sign "$key" "$sha")" ]; then
      room $((size / 1024 + 1)) "$key"
      s3 get-object --key "$key" --version-id "$version" "$got" < /dev/null > /dev/null \
        || die "the store did not hand over $key: nothing fetched. Try again, or name another copy of \`list\`"
      if [ "$(sha256sum "$got" | cut -d' ' -f1)" = "$sha" ]; then
        cat "$got"
        echo "backup: $key, received by the store at $at" >&2
        return
      fi
    fi
    echo "backup: LEFT OUT: $key as stored at $at is not what this service sent under that name" >&2
  done < "$got.list"
  die "no copy of this service's under $from in $BACKUP_S3_BUCKET"
}

drill() {
  only_one
  room 1 "a drill"
  # shellcheck disable=SC2046  # two words, split on purpose
  set -- $(disk)
  most=$((($1 - $2) * 1024))
  given=$(mktemp "$dir/.work.XXXXXX")
  trap 'rm -f "$given" "$given."*' EXIT
  head -c "$most" > "$given"
  [ "$(wc -c < "$given")" -lt "$most" ] || die "the dump given is larger than $dir can take and leave $2 KB free for the database: not drilled"
  pg_restore -l "$given" | sed -n 's/^; *Archive created at /made at: /p'
  guard disk sh "$0" _restore "$given" "$given.restored"
  [ -s "$given.restored" ] || die "the dump holds no table"
  if ! live -c 'select 1' > /dev/null 2>&1; then
    echo "table|restored"
    cat "$given.restored"
    say "the dump restores. NOT COMPARED: no live database answers at PGHOST"
    return
  fi
  guard live sh "$0" _count > "$given.live" || die "the dump restores, and the live database could not be counted beside it"
  totals "$given.live"
  echo "table|restored|live"
  awk -F'|' 'NR == FNR { had[$1] = $2; next }
    { got = ($1 in had) ? had[$1] : "none"
      print $1 "|" got "|" $2 (got == 0 && $2 > 0 ? "   <- empty in the dump" : "")
      if (got == "none" && $2 > 0) bad = 1 }
    END { exit bad }' "$given.restored" "$given.live" || die "the restored database lacks a table the live one has rows in"
  ! shrunk "$given.live" "$given.restored" || die "the restored database lacks most of the rows the live one has"
  say "drill OK (the live database was only read)"
}

# $1 is a mark directly in $dir, written less than $2 minutes ago; one dated in the future is not recent.
recent() { find "$dir/$1" -mmin -"$2" ! -mmin -0 2> /dev/null | grep -q .; }

case ${1:-run} in
  run)
    # Told to stop, it ends its round first, which clears the disk of what it had not finished.
    round=
    trap 'trap "" TERM INT; [ -z "$round" ] || { kill -TERM "-$round" 2> /dev/null || kill -TERM "$round" 2> /dev/null || :; wait "$round" || :; }; exit 0' TERM INT
    pause() { sleep "$1" & wait $!; }
    [ -n "${BACKUP_HEARTBEAT_URL:-}" ] || echo "backup: BACKUP_HEARTBEAT_URL is not set: nobody is told when the rounds stop" >&2
    again=$((every < 3600 ? every : 3600))
    (only_one) || : # what one that was killed left behind goes now, not with the next round
    # A restart does not bring the next round forward: each one leaves a copy nobody can delete.
    last=$(cat "$dir/sent" 2> /dev/null || echo 0)
    left=$((last + every - $(date +%s)))
    if [ "$left" -gt 0 ] && [ "$left" -le "$every" ] && [ "$(cat "$dir/proven" 2> /dev/null)" = "$(date -u +%Y-%m-%d)" ]; then
      say "the next round is in $left seconds"
      pause "$left"
    fi
    while :; do
      next=$(($(date +%s) + every))
      setsid "$0" once & # a group of its own, so that all of it can be told to stop
      round=$!
      if wait "$round"; then
        round=
        beat ''
      else
        round=
        # A round whose copy left brings the next one no closer: the store keeps each for the lock's time.
        [ "$(cat "$dir/sent" 2> /dev/null || echo 0)" -ge $((next - every)) ] || next=$(($(date +%s) + again))
        echo "backup: this round FAILED; the next one is in $((next - $(date +%s))) seconds" >&2
        beat /fail
      fi
      left=$((next - $(date +%s)))
      [ "$left" -le 0 ] || pause "$left"
    done
    ;;
  once) once ;;
  health)
    recent sent $((every / 60 + 121)) || die "no copy has left this server for $((every / 60 + 120)) minutes"
    recent proven 2880 || die "no dump has been restored in two days"
    [ -z "${BACKUP_FILES_DIR:-}" ] || recent files 2880 || die "the files have not left this server in two days"
    case ${BACKUP_HEARTBEAT_URL:-} in
      http://?* | https://?*) ;;
      '') die "BACKUP_HEARTBEAT_URL is not set: nobody is told when copies stop" ;;
      *) die "BACKUP_HEARTBEAT_URL is no http:// or https:// address: nobody is told when copies stop" ;;
    esac
    ;;
  list)
    # shellcheck disable=SC2086
    need BACKUP_NAME $store_vars
    copies "db/$BACKUP_NAME-"
    copies "files/$BACKUP_NAME-"
    ;;
  fetch)
    # shellcheck disable=SC2086
    need BACKUP_NAME $store_vars
    fetch "${2:-}"
    ;;
  drill)
    need PGHOST PGUSER PGPASSWORD PGDATABASE
    drill
    ;;
  accept)
    case ${2:-} in
      db) lost=proven.counts ;;
      files) lost=files.count ;;
      *) die "say which loss was meant: accept db, or accept files" ;;
    esac
    only_one
    rm -f "$dir/$lost"
    say "the next one is judged on its own"
    ;;
  # what `guard` runs
  _disk) disk ;;
  _dump) dump "$2" "$3" ;;
  _restore) restore "$2" "$3" ;;
  _count) { echo 'begin;'; count_sql; } | live -F'|' ;;
  _seal) archive "$BACKUP_FILES_DIR" "$dir/.held" | age -r "$BACKUP_AGE_RECIPIENT" -o "$2" ;;
  *) die "unknown command '$1': run, once, health, list, fetch [KEY], drill, accept db|files" ;;
esac
