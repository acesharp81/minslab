#!/usr/bin/env bash
# Encrypted core backup and an isolated PostgreSQL restore rehearsal, never a live restore.
set -euo pipefail
umask 077
root=/var/backups/poc07-core
key=/etc/poc07/core-backup.key
project=${POC07_PROJECT_DIR:?Set POC07_PROJECT_DIR}
mode=${1:-daily}
case "$mode" in daily|smoke|verify) ;; *) exit 2 ;; esac
[[ $(id -u) == 0 && -s "$key" && -d "$root" ]] || exit 1
exec 9>"$root/backup.lock"
flock -n 9 || { [[ "$mode" == daily ]] && exit 75; exit 1; }
work=$(mktemp -d "$root/.pending-XXXXXXXX")
db=poc07-national-assembly-db
scratch=
cleanup() {
  if [[ -n "$scratch" ]]; then docker rm -fv "$scratch" >/dev/null || true; fi
  if [[ "$work" == "$root"/.pending-* ]]; then rm -rf -- "$work"; fi
}
trap cleanup EXIT
export GNUPGHOME="$work/gpg"
mkdir -m700 "$GNUPGHOME"
gpg_opts=(--quiet --batch --pinentry-mode loopback --passphrase-file "$key" --no-symkey-cache)
encrypt() { gpg "${gpg_opts[@]}" --symmetric --cipher-algo AES256 --compress-algo none --output "$1"; }
decrypt() { gpg "${gpg_opts[@]}" --decrypt "$1"; }
pg() { docker exec -i "$db" sh -ec 'exec "$@" -U "$POSTGRES_USER" -d "$POSTGRES_DB"' pg "$@"; }
available=$(df --output=avail -B1 "$root" | tail -1)
required=$((50 * 1024**3))
live_backup=0
if [[ "$mode" != smoke ]]; then
  size=$(pg psql -XAtq -c 'SELECT pg_database_size(current_database())')
  required=$((required + size * 2))
  active=$(pg psql -XAtq -c "SELECT count(*) FROM live_broadcasts WHERE lifecycle_status='LIVE'")
  if (( active )); then
    if [[ "$mode" != daily || "$(python3 -I -B /usr/local/sbin/poc07-backup-window)" != ready ]]; then
      echo 'Active broadcast: backup deferred' >&2
      exit 75
    fi
    live_backup=1
    echo 'Overdue daily backup admitted with reduced priority'
  fi
fi
if ((available < required)); then echo 'Insufficient disk reserve' >&2; exit 1; fi

restore_test() {
  local set="$1"
  (cd "$set" && sha256sum --status -c SHA256SUMS)
  local image
  image=$(docker inspect --format '{{.Image}}' "$db")
  scratch=$(docker run --network none -d --memory 1536m --cpus 1 --mount type=tmpfs,destination=/run/postgresql \
    -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=verify -e PGDATA=/var/lib/postgresql/data/test \
    "$image" postgres -c listen_addresses='' -c max_parallel_workers_per_gather=0)
  for i in {1..50}; do
    if docker exec "$scratch" sh -ec 'test "$(cat /proc/1/comm)" = postgres && pg_isready -U postgres -d verify' >/dev/null 2>&1; then break; fi
    sleep 1
  done
  decrypt "$set/postgres.dump.gpg" | docker exec -i "$scratch" pg_restore -U postgres -d verify --exit-on-error --no-owner --no-privileges
  docker exec "$scratch" psql -XAtq -v ON_ERROR_STOP=1 -U postgres -d verify -c \
    'SELECT count(*) FROM live_broadcasts; SELECT count(*) FROM meeting_briefs; SELECT count(*) FROM schema_migrations;'
  decrypt "$set/state.tar.gpg" | tar -xf - -C "$work" -- gateway.sqlite3
  python3 - "$work/gateway.sqlite3" <<'PY'
import sqlite3,sys
with sqlite3.connect(sys.argv[1]) as conn:
    if conn.execute('pragma quick_check').fetchall() != [('ok',)]:
        raise SystemExit("Gateway backup integrity failed")
PY
  echo 'Isolated restore and SQLite checks passed'
}

if [[ "$mode" == verify ]]; then
  latest=$(find "$root" -mindepth 1 -maxdepth 1 -type d -name 'daily-*' -printf '%f\n' | sort | tail -1)
  [[ -n "$latest" ]] || exit 1
  restore_test "$root/$latest"
  exit 0
fi
mkdir "$work/result"
args=(--format=custom --compress=1 --lock-wait-timeout=5s --no-privileges --no-owner)
if [[ "$mode" == smoke ]]; then args+=(--schema-only); fi
priority=()
if (( live_backup )); then
  priority=(nice -n 15 ionice -c 3)
fi
# The Docker client does not propagate systemd's I/O priority to exec processes.
# Limit compressed output so a fast source cannot saturate disk or backup CPU.
limit_stream() {
  if (( ! live_backup )); then cat; return; fi
  python3 -I -B -c '
import sys, time
deadline = time.monotonic()
while block := sys.stdin.buffer.read(256*1024):
    sys.stdout.buffer.write(block)
    deadline = max(deadline, time.monotonic()) + len(block)/(16*1024**2)
    time.sleep(max(0.0, deadline-time.monotonic()))
'
}
pg "${priority[@]}" pg_dump "${args[@]}" | limit_stream | encrypt "$work/result/postgres.dump.gpg"
decrypt "$work/result/postgres.dump.gpg" | limit_stream | docker exec -i "$db" "${priority[@]}" pg_restore --file=/dev/null --no-owner --no-privileges
python3 - "$project/data/openrouter_gateway.sqlite3" "$work/gateway.sqlite3" <<'PY'
from pathlib import Path
import sqlite3,sys
with sqlite3.connect(Path(sys.argv[1]).as_uri()+'?mode=ro',uri=True) as source, sqlite3.connect(sys.argv[2]) as target:
    source.backup(target,pages=512)
PY
tar -cf - -C "$work" gateway.sqlite3 -C "$project/data" processed config | encrypt "$work/result/state.tar.gpg"
decrypt "$work/result/state.tar.gpg" | tar -tf - >/dev/null
(cd "$work/result" && sha256sum *.gpg > SHA256SUMS)
if [[ "$mode" == smoke ]]; then restore_test "$work/result"; exit 0; fi
stamp=$(date -u +%Y%m%dT%H%M%SZ)
mv "$work/result" "$root/daily-$stamp"
echo "Core backup completed $stamp"
# Only rotate sets produced here, after a successful new backup. Leave all original data intact.
python3 - "$root" <<'PY'
from pathlib import Path
import sys,re,shutil
sets=sorted(p for p in Path(sys.argv[1]).iterdir() if re.fullmatch('daily-[0-9]{8}T[0-9]{6}Z',p.name) and p.is_dir() and not p.is_symlink())
for path in sets[:-5]:
    if {p.name for p in path.iterdir()} == {'SHA256SUMS','postgres.dump.gpg','state.tar.gpg'}:
        shutil.rmtree(path)
PY
