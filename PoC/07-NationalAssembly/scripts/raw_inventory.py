#!/usr/bin/env python3
"""Measure closed raw date folders, without reading any payloads."""
from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from archive_raw import idle


def measure(raw: Path, today: date, previous: dict, check: Callable[[], None]) -> dict:
    days = {}
    for offset in range(1, 9):
        day = (today - timedelta(days=offset)).strftime("%Y/%m/%d")
        daily = {}
        for source in sorted(raw.iterdir()):
            path = source / day
            if not path.is_dir() or path.resolve() != path:
                continue
            check()
            mtime = path.stat().st_mtime_ns
            old = previous.get(day, {}).get(source.name, {})
            if old.get("mtime_ns") == mtime:
                daily[source.name] = old
                continue
            count = logical = 0
            with os.scandir(path) as entries:
                for item in entries:
                    if count % 1000 == 0:
                        check()
                    if item.name.startswith("."):
                        continue
                    info = item.stat(follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode):
                        count += 1
                        logical += info.st_size
            if path.stat().st_mtime_ns != mtime:
                raise InterruptedError("directory changed")
            daily[source.name] = dict(mtime_ns=mtime, files=count, logical_bytes=logical)
        days[day] = daily
    return days


def main() -> None:
    data = Path("data").resolve()
    output = data / "processed/raw-inventory.json"
    previous = json.loads(output.read_text()) if output.exists() else {}
    last = 0.0

    def check() -> None:
        nonlocal last
        if time.monotonic() - last >= 3:
            idle(data)
            last = time.monotonic()

    check()
    days = measure(data / "raw", datetime.now(timezone.utc).date(), previous.get("days", {}), check)
    totals = {day: sum(row["logical_bytes"] for row in sources.values()) for day, sources in days.items()}
    latest, prior = list(totals.values())[:2]
    summary = {"daily_logical_bytes": totals, "delta_bytes": latest-prior}
    with tempfile.NamedTemporaryFile("w", dir=output.parent, delete=False) as tmp:
        json.dump({"days": days, **summary}, tmp)
    Path(tmp.name).replace(output)
    print(json.dumps(summary))


if __name__ == "__main__":
    try:
        main()
    except InterruptedError:
        print("raw inventory deferred")
        raise SystemExit(75)
