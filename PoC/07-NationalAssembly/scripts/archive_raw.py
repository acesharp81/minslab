#!/usr/bin/env python3
"""Lossless local archival. Only closed daily folders and named source types are eligible."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
from datetime import date, datetime, timezone
from zipfile import ZipFile, ZIP_DEFLATED
from collections.abc import Callable

DAYS = {"committee_minutes_body": 30, "plenary_minutes_body": 30,
        "assembly_live_list": 7, "assembly_live_play": 7, "assembly_schedule": 7,
        "executive_ministry_briefing_list": 7, "executive_ministry_press_release_list": 7,
        "executive_state_council_list": 7, "president_state_council_list": 7,
        "ktv_broadcast_schedule": 7, "ktv_onair_schedule": 7}
MEMBER = re.compile(r"[a-f0-9]{64}\.(?:html|xml|json)")
ARCHIVE = "payloads.zip"


def checked_bytes(path: Path) -> bytes:
    if not stat.S_ISREG(path.lstat().st_mode) or not MEMBER.fullmatch(path.name):
        raise ValueError("unsafe entry")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != path.stem:
        raise ValueError("source hash mismatch")
    return data


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def signature(p: Path) -> tuple[int, ...]:
    s = p.lstat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def archive_day(folder: Path, guard: Callable[[], None], *, compact: bool) -> tuple[int, int, int]:
    # Keep manifests at their original paths. Late additions stay uncompressed.
    archive = folder / ARCHIVE
    if archive.is_symlink():
        raise ValueError("unsafe archive")
    files = {p.name: p for p in folder.iterdir() if MEMBER.fullmatch(p.name)}
    if not files:
        return 0, 0, 0
    guard()
    ids = {name: signature(p) for name, p in files.items()}
    size = sum(s[2] for s in ids.values())
    if not archive.exists():
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".archive-", delete=False) as out:
            tmp = Path(out.name)
        try:
            with ZipFile(tmp, "w", compression=ZIP_DEFLATED, compresslevel=1) as z:
                for name, p in files.items():
                    guard()
                    z.writestr(name, checked_bytes(p))
            with tmp.open("rb") as f:
                os.fsync(f.fileno())
            if tmp.stat().st_size >= size:
                return 0, 0, 0
            os.link(tmp, archive)
            sync_dir(folder)
        finally:
            tmp.unlink(missing_ok=True)
    if not stat.S_ISREG(archive.lstat().st_mode):
        raise ValueError("unsafe archive file")
    version = signature(archive)
    with ZipFile(archive) as z:
        members = set(z.namelist())
        if len(members) != len(z.filelist) or any(not MEMBER.fullmatch(n) for n in members):
            raise ValueError("invalid archive index")
        # Also verify already-converted entries after any interrupted run.
        for name in members:
            guard()
            if hashlib.sha256(z.read(name)).hexdigest() != name.split(".")[0]:
                raise ValueError("restored hash mismatch")
            if name in files and checked_bytes(files[name]) != z.read(name):
                raise ValueError("archive mismatch")
    selected = members.intersection(files)
    if compact:
        for name in selected:
            guard()
            if signature(archive) != version or signature(files[name]) != ids[name]:
                raise ValueError("changed while archiving")
            # Remove only the redundant, verified loose copy. Never remove an archive or manifest.
            files[name].unlink()
        sync_dir(folder)
    return len(selected), sum(ids[n][2] for n in selected), version[2]


def idle(data: Path) -> None:
    live = json.loads((data / "processed/live_status.json").read_text())
    age = time.time() - datetime.fromisoformat(live["checked_at"]).timestamp()
    assembly = live["assembly"]
    # A recessed session has live_count=0 until the webcast resumes.
    if (not 0 <= age <= 150 or assembly["live_count"] != 0
            or assembly.get("source_status") != "OFFICIAL"
            or any(any(term in str(item.get("status_text") or "") for term in
                       ("정회", "계속예정", "속개예정", "재개예정"))
                   for item in assembly.get("items", []))
            or live["executive"]["is_live"] is not False):
        raise InterruptedError("broadcast or monitoring unavailable")
    if shutil.disk_usage(data).free < 110 * 1024**3:
        raise InterruptedError("low disk reserve")


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--compact", action="store_true")
    args.add_argument("--limit", type=int)
    args.add_argument("--source", choices=list(DAYS))
    args.add_argument("--data", type=Path, default=Path("data"))
    args.add_argument("--as-of", type=date.fromisoformat)
    args.add_argument("--budget-seconds", type=int)
    opt = args.parse_args()
    os.umask(0o077)
    data = opt.data.resolve()
    started = time.monotonic()
    last = 0.0
    def guard() -> None:
        nonlocal last
        if time.monotonic() - last >= 3:
            if opt.budget_seconds and time.monotonic() - started >= opt.budget_seconds:
                raise InterruptedError("time slice complete")
            idle(data)
            last = time.monotonic()
    today = datetime.now(timezone.utc).date()
    if opt.as_of:
        if opt.as_of > today:
            args.error("future cutoffs are not allowed")
        today = opt.as_of
    marker = data / "processed" / f".archive-{today:%Y%m%d}.complete"
    totals = [0, 0, 0]
    count = 0
    with (data / "processed/.raw-archive.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        guard()
        for source, minimum in DAYS.items():
            if opt.source and source != opt.source:
                continue
            root = data / "raw" / source
            for folder in sorted(root.glob("20??/??/??")):
                if folder.resolve() != folder or not folder.is_dir():
                    continue
                day = date.fromisoformat("-".join(folder.parts[-3:]))
                if (today - day).days < minimum:
                    continue
                if (time.time()-folder.stat().st_mtime < (minimum-1)*86400
                        and not (folder / ARCHIVE).exists()):
                    continue
                guard()
                stats = archive_day(folder, guard, compact=opt.compact)
                if stats[0]:
                    totals = [a+b for a,b in zip(totals,stats)]
                    count += 1
                    print(source, day, *stats, "cumulative", *totals, flush=True)
                    if opt.limit and count >= opt.limit:
                        return
        print("done", *totals)
        if opt.compact and opt.as_of and not opt.source and not opt.limit:
            marker.touch(mode=0o600, exist_ok=True)


if __name__ == "__main__":
    try:
        main()
    except (InterruptedError, BlockingIOError) as exc:
        print("deferred", type(exc).__name__)
        raise SystemExit(75)
