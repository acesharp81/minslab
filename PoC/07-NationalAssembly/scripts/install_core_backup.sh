#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $(id -u) == 0 ]]
here="$(cd "$(dirname "$0")" && pwd)"
project="$(cd "$here/.." && pwd)"
install -d -o root -g root -m700 /etc/poc07 /var/backups/poc07-core
key=/etc/poc07/core-backup.key
if [[ ! -e "$key" ]]; then openssl rand -hex 32 > "$key"; fi
[[ -s "$key" ]]
install -m700 -o root -g root "$here/backup_window.py" /usr/local/sbin/poc07-backup-window
install -m700 -o root -g root "$here/core_backup.sh" /usr/local/sbin/poc07-core-backup
POC07_PROJECT_DIR="$project" /usr/local/sbin/poc07-core-backup smoke
for mode in daily verify; do
 name="poc07-core-$mode"
 when='*-*-* 02:15:00 Asia/Seoul'
 if [[ "$mode" == verify ]]; then when='Sun *-*-* 04:15:00 Asia/Seoul'; fi
 cat > "/etc/systemd/system/$name.service" <<EOF
[Unit]
Description=PoC7 encrypted core backup $mode
After=docker.service
[Service]
Type=oneshot
Environment="POC07_PROJECT_DIR=$project"
ExecStart=/usr/local/sbin/poc07-core-backup $mode
Nice=15
IOSchedulingClass=idle
TimeoutStartSec=3h
UMask=0077
EOF
 cat > "/etc/systemd/system/$name.timer" <<EOF
[Unit]
Description=PoC7 backup schedule $mode
[Timer]
OnCalendar=$when
[Install]
WantedBy=timers.target
EOF
 chmod 644 "/etc/systemd/system/$name."{service,timer}
done
systemctl daemon-reload
systemctl enable --now poc07-core-daily.timer poc07-core-verify.timer
