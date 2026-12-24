#!/usr/bin/env bash
# On a provisioned installation pass separate URLs to Compose without writing expanded YAML.
set -euo pipefail
cd "$(dirname "$0")/.."
for group in api capture watch processing; do
  url=$(sed -n 's/^DATABASE_URL=//p' ".runtime-db/$group.env")
  [[ -n "$url" ]] || exit 1
  export "POC07_${group^^}_DATABASE_URL=$url"
done
export POC07_DB_POOL_SIZE=${POC07_DB_POOL_SIZE:-2}
exec docker compose "$@"
