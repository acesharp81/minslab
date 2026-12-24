#!/usr/bin/env bash
# Install the verified worker rollout controller. Does not restart application containers.
set -euo pipefail
[[ $(id -u) == 0 ]]
cd "$(dirname "$0")/.."
candidate=${1:?expected immutable candidate image ID}
old=${2:?expected original container ID}
image=${3:?expected original image ID}
unit=${4:-poc07-caption-cutover-1222.service}
[[ $unit =~ ^poc07-caption-cutover-[0-9]+\.service$ ]]
[[ $candidate =~ ^sha256:[a-f0-9]{64}$ && $old =~ ^[a-f0-9]{64}$ && $image =~ ^sha256:[a-f0-9]{64}$ ]]
name=poc07-national-assembly-watch-worker
[[ $(docker inspect -f '{{.Id}} {{.Image}} {{.State.Status}}' "$name") == "$old $image running" ]]
[[ $(docker image inspect -f '{{.Id}}' "$candidate") == "$candidate" ]]
root=/var/lib/poc07-watch-release
[[ ! -e $root/release.json && ! -e $root/state.json ]]
umask 077
install -d -m700 "$root"
install -d -m755 "$root/control"
install -o root -g root -m700 scripts/guarded_watch.py /usr/local/sbin/poc07-watch-release
install -o root -g root -m644 deploy/systemd/poc07-watch-release.{service,timer} /etc/systemd/system/
python3 -I -B - "$old" "$candidate" "$unit" "$PWD/data/processed/live_status.json" "$root" <<'PY'
import json,sys,time
from pathlib import Path
old,image,unit,source,root=sys.argv[1:]
config=dict(original=old,image=image,source=source,caption_unit=unit,expires=time.time()+7*86400)
with (Path(root)/'release.json').open('x') as f:
    json.dump(config,f)
PY
systemctl daemon-reload
systemctl enable --now poc07-watch-release.timer
systemctl start poc07-watch-release.service
