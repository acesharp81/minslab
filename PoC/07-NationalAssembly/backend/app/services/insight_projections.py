"""Precompute only shared, public data. Keep live status, search and paging request-local."""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
import json
import logging
from pathlib import Path
from threading import Event, Lock
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from ..db.connection import connect
from ..db.policy_issue_repository import PolicyIssueRepository
from ..db.schedule_repository import ScheduleRepository
from .cross_institution_flow import build_specific_cross_institution_flow

logger = logging.getLogger("uvicorn.error")


def month_range(today: date) -> tuple[date, date]:
    first = today.replace(day=1)
    last = first.replace(day=calendar.monthrange(today.year, today.month)[1])
    return (first - timedelta(days=(first.weekday() + 1) % 7),
            last + timedelta(days=(5 - last.weekday()) % 7))


class InsightProjections:
    def __init__(self) -> None:
        self._calendar: tuple | None = None
        self._cross: tuple | None = None
        self._cross_lock = Lock()

    def calendar(self, connection: Any, start: date, end: date, *, warm: bool = False) -> list:
        snapshot = self._calendar
        if not warm and (not snapshot or snapshot[:2] != (start, end)):
            return ScheduleRepository(connection).list_schedule_range(start, end)
        # Source document versions are immutable. A new schedule version inserts an entry.
        version = connection.execute("""
            SELECT current_database(), pg_postmaster_start_time(), relid,
                   pg_relation_filenode(relid), n_tup_ins, n_tup_upd, n_tup_del
            FROM pg_stat_user_tables WHERE schemaname='public' AND relname='schedule_entries'
        """).fetchone()
        if (version and snapshot and snapshot[:3] == (start, end, version)
                and monotonic() < snapshot[3]):
            return [row.copy() for row in snapshot[4]]
        items = ScheduleRepository(connection).list_schedule_range(start, end)
        if warm and version:
            self._calendar = (start, end, version, monotonic() + 1800, items)
        return [row.copy() for row in items]

    def cross(self, source: bytes, issues: dict, committee: str | None = None) -> dict:
        # Each successful issue rebuild publishes a new immutable result object.
        # Keep only the unfiltered overview. Never cache a user's query.
        if committee:
            subset = [row for row in issues.get("items", [])
                      if (row.get("latest_legislative_meeting") or {}).get("committee_name") == committee]
            return build_specific_cross_institution_flow(
                json.loads(source).get("items", []), {**issues, "items": subset})
        with self._cross_lock:
            cached = self._cross
            if cached and cached[0] == source and cached[1] is issues:
                return cached[2]
            result = build_specific_cross_institution_flow(json.loads(source).get("items", []), issues)
            self._cross = (source, issues, result)
            return result

    def run(self, stop: Event, database_url: str, directory: Path, timezone: str) -> None:
        while not stop.is_set():
            for kind in ("calendar", "policy"):
                if stop.is_set():
                    return
                try:
                    with connect(database_url) as connection:
                        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                        connection.execute("SET LOCAL statement_timeout='30s'")
                        connection.execute("SET LOCAL lock_timeout='2s'")
                        if kind == "calendar":
                            today = datetime.now(ZoneInfo(timezone)).date()
                            self.calendar(connection, *month_range(today), warm=True)
                        else:
                            issues = PolicyIssueRepository(connection).specific_issue_flow()
                    if kind == "policy":
                        self.cross((directory / "executive_briefings.json").read_bytes(), issues)
                except Exception as exc:
                    logger.warning("insights.refresh_failed kind=%s type=%s", kind, type(exc).__name__)
            stop.wait(60)
