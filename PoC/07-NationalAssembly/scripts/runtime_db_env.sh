#!/usr/bin/env bash
# Usage: runtime_db_env.sh service generated-env. Never print role credentials.
set -euo pipefail
dir="$(cd "$(dirname "$0")/.." && pwd)/.runtime-db"
[[ -d "$dir" ]] || exit 0
case "$1" in
  api) group=api ;;
  schedule|live-monitor|caption|executive-caption) group=capture ;;
  watch|watch-summary|notification) group=watch ;;
  *) group=processing ;;
esac
file="$dir/$group.env"
[[ -s "$file" ]] && grep -Eq '^DATABASE_URL=.+$' "$file" || exit 1
sed -i '/^DATABASE_URL=/d' "$2"
cat "$file" >> "$2"
if ! grep -Eq '^POC07_DB_POOL_SIZE=[0-9]+$' "$2"; then
  size=2
  if [[ "$group" == api ]]; then size=6; fi
  echo "POC07_DB_POOL_SIZE=$size" >> "$2"
fi
