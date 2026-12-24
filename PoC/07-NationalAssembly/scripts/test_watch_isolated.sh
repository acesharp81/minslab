#!/usr/bin/env bash
# Run from the project. Requires a test Python with pytest and dependencies.
set -euo pipefail
cd "$(dirname "$0")/.."
pg_image=$(docker inspect -f '{{.Image}}' poc07-national-assembly-db)
work=$(mktemp -d /tmp/poc07-test.XXXXXXXX)
mkdir "$work/socket"
instance=$(docker run -d --rm --network none --cpus .65 --memory 512m \
  --tmpfs /var/lib/postgresql/data:rw,size=275m \
  --mount "type=bind,src=$work/socket,dst=/var/run/postgresql" \
  -e POSTGRES_DB=watch_trial -e POSTGRES_HOST_AUTH_METHOD=trust \
  -e PGDATA=/var/lib/postgresql/data/test "$pg_image" postgres -c listen_addresses='' \
  -c shared_buffers=32MB -c max_parallel_workers_per_gather=0)
cleanup() {
  docker stop -t 5 "$instance" >/dev/null
  rmdir "$work/socket" "$work" 2>/dev/null || true
}
trap cleanup EXIT
for _ in {1..60}; do
  if docker exec "$instance" sh -c 'test "$(cat /proc/1/comm)" = postgres && pg_isready -U postgres -d watch_trial >/dev/null'; then break; fi
  sleep .4
done
dsn="postgresql://postgres@/watch_trial?host=$work/socket"
test_python() {
  env -i PATH="$PATH" HOME="$work" LANG=C.UTF-8 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
    PYTHONPATH="${WATCH_CODE:-backend}:backend/tests:${TEST_DEPS:-}" \
    WATCH_TEST_DATABASE_URL="$dsn" SHARED_TEST_DATABASE_URL="$dsn" DATABASE_URL="$dsn" \
    "${TEST_PYTHON:-python3}" -B "$@"
}
test_python -c 'import os; from app.db.migrate import apply_migrations;print("test migrations",len(apply_migrations(os.environ["DATABASE_URL"])))'
test_python -m pytest -p no:cacheprovider -q --tb=line \
  backend/tests/test_{watch_reuse,watch_lifecycle,watch_polling,session_maintenance,live_monitor,summary_pool_schedule,transcript_presentation,brief_projection}.py \
  backend/tests/test_{guarded_watch,backup_window,processing_reuse,read_projection_cache,ontology_review_worker,ontology_semantic,ontology_sources,structure_review,summary_worker,live_discussion_worker,report_finalization}.py \
  backend/tests/test_{live_discussion_classification,summary_cache,speaker_schema,official_source_speakers,structure_source_windows,official_speaker_presentation}.py
