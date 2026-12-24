#!/usr/bin/env python3
"""Private 15-minute PoC7 counters. No query text, user identifiers, tokens or payloads."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

DB = "poc07-national-assembly-db"
BACKUPS = Path("/var/backups/poc07-core")
HISTORY = Path("/var/lib/poc07-metrics/samples.json")
DAY = 86400
SQL = """
SELECT json_build_object(
 'db_size', pg_database_size(current_database()), 'sessions', sessions,
 'temp_bytes', temp_bytes, 'deadlocks', deadlocks, 'resets', stats_reset,
 'connections', numbackends, 'live', (SELECT count(*) FROM live_broadcasts WHERE lifecycle_status='LIVE'),
 'stt_active', (SELECT count(*) FROM live_broadcasts WHERE lifecycle_status='LIVE'
     AND active_transcript_source='AI_STT'),
 'official_active', (SELECT count(*) FROM live_broadcasts WHERE lifecycle_status='LIVE'
     AND active_transcript_source='OFFICIAL_CAPTION'),
 'live_caption_age_s', (SELECT max(greatest(0,extract(epoch FROM now()-last_caption_received_at)::int))
     FROM live_broadcasts WHERE lifecycle_status='LIVE' AND last_caption_received_at IS NOT NULL),
 'live_without_caption', (SELECT count(*) FROM live_broadcasts WHERE lifecycle_status='LIVE'
     AND last_caption_received_at IS NULL),
 'official_returns_24h', (SELECT count(*) FROM transcript_source_sessions h
     WHERE transition='START' AND source_type='OFFICIAL_CAPTION' AND occurred_at>now()-interval '24 hours'
       AND (SELECT prev.source_type FROM transcript_source_sessions prev
            WHERE prev.broadcast_id=h.broadcast_id AND prev.transition='START'
              AND prev.occurred_at<h.occurred_at ORDER BY prev.occurred_at DESC LIMIT 1)='AI_STT'),
 'waiting_episodes', (SELECT count(*) FROM watch_topic_episodes WHERE status='WAITING'),
 'official_retries', (SELECT count(*) FROM meeting_official_integration_jobs WHERE status='RETRY_WAIT'),
 'starts_24h', (SELECT count(*) FROM transcript_source_sessions
     WHERE transition='START' AND occurred_at > now()-interval '24 hours'),
 'stops_24h', (SELECT count(*) FROM transcript_source_sessions
     WHERE transition='STOP' AND occurred_at > now()-interval '24 hours'),
 'reports_24h', (SELECT count(*) FROM meeting_briefs WHERE generated_at > now()-interval '24 hours'),
 'audio_requests_24h', (SELECT count(*) FROM audio_usage_events WHERE created_at > now()-interval '24 hours')
) FROM pg_stat_database WHERE datname=current_database()
"""


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=20).stdout.strip()


def backup_stats(root: Path) -> dict[str, int]:
    # Only complete, published sets count. Never read encrypted contents or keys here.
    sets = []
    for folder in root.glob("daily-*"):
        if folder.is_symlink() or not folder.is_dir():
            continue
        try:
            stamp = datetime.strptime(folder.name, "daily-%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        files = [folder / name for name in ("SHA256SUMS", "postgres.dump.gpg", "state.tar.gpg")]
        if all(not f.is_symlink() and f.is_file() and f.stat().st_size > 0 for f in files):
            sets.append((int(stamp.timestamp()), sum(f.stat().st_size for f in files)))
    return {"backup_time": max(sets, default=(0, 0))[0], "backup_bytes": sum(s for _, s in sets),
            "backup_count": len(sets)}


def service(mode: str) -> dict[str, str]:
    text = run("systemctl", "show", f"poc07-core-{mode}.service",
               "--timestamp=unix", "-p", "Result", "-p", "ActiveState", "-p", "ExecMainExitTimestamp")
    return dict(line.split("=", 1) for line in text.splitlines())


def collect() -> dict[str, Any]:
    result = json.loads(run("docker", "exec", "-e",
        "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000",
        DB, "psql", "-XAt", "-U", "national_assembly", "-d", "national_assembly", "-c", SQL))
    log = run("docker", "inspect", "--format", "{{.LogPath}}", DB)
    mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    cpu = [int(v) for v in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    result.update(time=int(time.time()), disk_free=shutil.disk_usage(BACKUPS).free,
                  db_log_bytes=Path(log).stat().st_size if log else 0,
                  mem_available=int(mem["MemAvailable"].split()[0]) * 1024,
                  cpu_ticks=sum(cpu), cpu_idle=cpu[3], cpu_iowait=cpu[4],
                  backup_mode="local", **backup_stats(BACKUPS))
    for mode in ("daily", "verify"):
        unit = service(mode)
        result[mode] = "running" if unit["ActiveState"] == "activating" else unit["Result"]
        if mode == "verify":
            result["verified"] = 0
            if result[mode] == "success" and unit.get("ExecMainExitTimestamp"):
                result["verified"] = int(unit["ExecMainExitTimestamp"].removeprefix("@"))
        result[mode + "_timer"] = run("systemctl", "show", "-p", "ActiveState", "--value",
                                       f"poc07-core-{mode}.timer")
    return result


def alerts(row: dict[str, Any], previous: dict[str, Any]) -> list[str]:
    issues = []
    if not row["backup_count"] or not -60 <= row["time"] - row["backup_time"] <= 30 * 3600:
        issues.append("backup_missing_or_stale")
    if row["time"] - (row["verified"] or row["monitor_start"]) > 8 * DAY:
        issues.append("restore_overdue")
    for mode in ("daily", "verify"):
        if row[mode] not in ("running", "success"):
            issues.append(mode + "_failed")
        if row[mode + "_timer"] != "active":
            issues.append(mode + "_timer_inactive")
    if row["disk_free"] < 50 * 1024**3 + 2 * row["db_size"]:
        issues.append("insufficient_backup_space")
    if row["db_log_bytes"] >= 1024**3:
        issues.append("db_log_maintenance")
    if previous and row["deadlocks"] > previous["deadlocks"]:
        issues.append("new_deadlock")
    return issues


def rates(last: dict[str, Any], prev: dict[str, Any]) -> dict[str, float]:
    if not prev or last["time"] <= prev["time"]:
        return {}
    minutes = (last["time"] - prev["time"]) / 60
    data = {}
    if last["resets"] == prev["resets"]:
        for key, unit, divisor in (("sessions", "connections_per_min", 1),
                                   ("temp_bytes", "temp_mib_per_min", 1024**2)):
            delta = last[key] - prev[key]
            if delta >= 0:
                data[unit] = round(delta / divisor / minutes, 2)
    total = last["cpu_ticks"] - prev["cpu_ticks"]
    idle = last["cpu_idle"] - prev["cpu_idle"]
    wait = last["cpu_iowait"] - prev["cpu_iowait"]
    if total > 0 and min(idle, wait) >= 0 and idle + wait <= total:
        data["host_cpu_pct"] = round((total - idle - wait) * 100 / total, 2)
        data["host_iowait_pct"] = round(wait * 100 / total, 2)
    return data


def record(file: Path, row: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    prev = rows[-1] if rows else {}
    row["monitor_start"] = prev.get("monitor_start", row["time"])
    row["verified"] = max(row["verified"], prev.get("verified", 0))
    row.update(rates(row, prev))
    row["alerts"] = alerts(row, prev)
    keep = [r for r in rows if row["time"] - 14 * DAY < r["time"] < row["time"]]
    temp = file.with_suffix(".tmp")
    temp.write_text(json.dumps(keep[-1499:] + [row]) + "\n")
    temp.replace(file)


def weekly(rows: list[dict[str, Any]], now: float) -> dict[str, Any]:
    recent = [r for r in rows if now-7*DAY <= r["time"] <= now]
    return {"samples": len(recent), "latest": recent[-1] if recent else None,
            "peak_live": max((r["live"] for r in recent), default=0),
            "live_samples": sum(r["live"] > 0 for r in recent),
            "stt_samples": sum(r.get("stt_active", 0) > 0 for r in recent),
            "peak_caption_age_s": max((r.get("live_caption_age_s") or 0 for r in recent), default=0),
            "samples_with_alerts": sum(bool(r["alerts"]) for r in recent),
            "min_disk_gib": min((r["disk_free"] // 1024**3 for r in recent), default=None),
            "peak_connections": max((r["connections"] for r in recent), default=None)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", action="store_true", help="Summarize the last seven days without sampling.")
    args = parser.parse_args()
    os.umask(0o077)
    rows = json.loads(HISTORY.read_text()) if HISTORY.exists() else []
    if args.summary:
        print(json.dumps(weekly(rows, time.time())))
        return 0
    row = collect()
    record(HISTORY, row, rows)
    # Local dated seven-day reviews. Keep the same horizon as the samples.
    date = datetime.fromtimestamp(row["time"], timezone.utc)
    if date.hour == 0:
        file = HISTORY.parent / date.strftime("review-%Y%m%d.json")
        if not file.exists():
            temp = file.with_suffix(".tmp")
            temp.write_text(json.dumps(weekly(rows + [row], row["time"])) + "\n")
            temp.replace(file)
        for review in HISTORY.parent.glob("review-????????.json"):
            if review.stat().st_mtime < row["time"]-14*DAY:
                review.unlink()
    print(json.dumps(row))
    return int(bool(row["alerts"]))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__}), file=sys.stderr)
        sys.exit(1)
