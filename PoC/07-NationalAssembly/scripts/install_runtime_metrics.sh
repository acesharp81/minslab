#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]]
cd "$(dirname "$0")/.."
install -m 0700 -o root -g root scripts/runtime_metrics.py /usr/local/sbin/poc07-runtime-metrics
install -m 0644 -o root -g root deploy/systemd/poc07-metrics.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now poc07-metrics.timer
systemctl start poc07-metrics.service
