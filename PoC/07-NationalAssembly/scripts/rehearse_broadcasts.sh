#!/usr/bin/env bash
# Disposable PostgreSQL on tmpfs. Neither container receives project credentials or external networking.
set -euo pipefail
cd "$(dirname "$0")/.."
image="${POC07_REHEARSAL_IMAGE:-$(docker inspect -f '{{.Image}}' poc07-national-assembly-api)}"
db="$(docker run -d --pull=never --network none --cpus=1 --memory=768m \
  --tmpfs /var/lib/postgresql/data:rw,size=384m -e POSTGRES_HOST_AUTH_METHOD=trust \
  -e POSTGRES_DB=poc07_rehearsal postgres:16-alpine -c listen_addresses=127.0.0.1)"
trap 'docker rm -fv "$db" >/dev/null' EXIT
for i in {1..60}; do
  if docker exec "$db" pg_isready -h 127.0.0.1 -U postgres -d poc07_rehearsal >/dev/null; then break; fi
  sleep 1
done
docker run --rm --pull=never --network "container:$db" --cpus=1 --memory=512m \
  --read-only --tmpfs /tmp:size=32m -e PYTHONDONTWRITEBYTECODE=1 -e POC07_DB_POOL_SIZE=2 \
  -v "$PWD/backend:/app/backend:ro" -v "$PWD/scripts:/app/scripts:ro" \
  --entrypoint python "$image" /app/scripts/rehearse_broadcasts.py
