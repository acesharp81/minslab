#!/usr/bin/env python3
"""Admission control for the local daily archive during a prolonged broadcast."""
from datetime import datetime, timezone
from pathlib import Path
import os
import time

ROOT = Path("/var/backups/poc07-core")
MAX_GAP = 36 * 3600
FILES = ("SHA256SUMS", "postgres.dump.gpg", "state.tar.gpg")


def latest_success(root: Path) -> float | None:
    latest = None
    for folder in root.glob("daily-*"):
        try:
            stamp = datetime.strptime(folder.name, "daily-%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if folder.is_symlink() or not folder.is_dir():
            continue
        paths = [folder / name for name in FILES]
        if all(not p.is_symlink() and p.is_file() and p.stat().st_size > 0 for p in paths):
            latest = max(latest or 0, stamp.timestamp())
    return latest


def permitted(last: float | None, now: float, available_kib: int, load: float, cpus: int) -> bool:
    return (last is not None and now - last >= MAX_GAP
            and available_kib >= 2 * 1024 * 1024 and load < 0.85 * cpus)


def ready() -> bool:
    available = next(int(s.split()[1]) for s in Path("/proc/meminfo").read_text().splitlines()
                     if s.startswith("MemAvailable:"))
    return permitted(latest_success(ROOT), time.time(), available, os.getloadavg()[0], len(os.sched_getaffinity(0)))


if __name__ == "__main__":
    print("ready" if ready() else "wait")
