"""Optional watch-worker optimizations. No external calls, migrations or shared cache."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import logging
from pathlib import Path
import time
from typing import Any
from uuid import UUID

CONTROL = Path("/run/kjon-watch/modes")
HEARTBEAT = Path("/tmp/kjon-watch-health.json")
FLAGS = {"boundaries", "matches", "project", "eligibility", "history"}
_enabled: set[str] = set()
_disabled = False
_counts: Counter[str] = Counter()
_next_check = 0.0
_next_heartbeat = 0.0


def begin_cycle() -> None:
    global _enabled
    try:
        requested = set(CONTROL.read_text(encoding="ascii").split())
    except (OSError, UnicodeError):
        requested = set()
    _enabled = requested if requested <= FLAGS and not _disabled else set()
    if "history" not in _enabled:
        _waits.clear()


def fallback() -> None:
    global _disabled
    if _enabled:
        _disabled = True
        _enabled.clear()
        _waits.clear()
        logging.getLogger(__name__).warning("watch reuse disabled; original processing resumed")


def heartbeat(ok: bool, elapsed: float) -> None:
    global _next_heartbeat
    _counts["cycles"] += 1
    _counts["errors"] += int(not ok)
    if not ok:
        fallback()
    now = time.monotonic()
    if ok and not _disabled and now < _next_heartbeat:
        return
    if not CONTROL.exists():
        return
    row = dict(time=time.time(), ok=ok, modes=sorted(_enabled), disabled=_disabled,
               elapsed_ms=round(elapsed*1000), counts=dict(_counts))
    try:
        temp = HEARTBEAT.with_suffix(".new")
        temp.write_text(json.dumps(row), encoding="ascii")
        temp.replace(HEARTBEAT)
        _next_heartbeat = now + 15
    except OSError:
        fallback()


# A boundary insert is a no-op only when the same key exists AND the
# max cursor belongs to a revision of this broadcast at/before the cutoff.
# Keep every other reconcile step (late detections, finalization, dispatch).
STABLE_SQL = """
SELECT b.id, b.ended_at
FROM live_broadcasts b
JOIN watch_meeting_boundaries m ON m.broadcast_id=b.id
 AND m.kind='ENDED' AND m.occurred_at=b.ended_at
 AND m.cutoff_cursor=b.source_last_event_cursor
 AND m.evidence->>'method'='BROADCAST_LIFECYCLE'
JOIN transcript_segment_revisions r ON r.event_cursor=b.source_last_event_cursor
 AND r.received_at<=b.ended_at
JOIN transcript_segments s ON s.id=r.segment_id AND s.broadcast_id=b.id
WHERE b.id=ANY(%s::uuid[]) AND b.source_system='assembly.webcast.go.kr'
 AND b.lifecycle_status='ENDED' AND b.ended_at<now()-interval '24 hours'
 AND NOT EXISTS (SELECT 1 FROM watch_broadcast_signals g
                 WHERE g.broadcast_id=b.id AND g.state='RECESS')
 AND NOT EXISTS (SELECT 1 FROM watch_topic_episodes e
                 JOIN watch_sessions w ON w.id=e.session_id
                 WHERE w.broadcast_id=b.id AND e.status IN ('OPEN','WAITING'))
 AND NOT EXISTS (SELECT 1 FROM watch_meeting_boundaries c
                 WHERE c.broadcast_id=b.id AND c.kind='RECESS' AND c.occurred_at>=b.ended_at)
"""


def pending_ends(db: Any, ended: list[tuple[UUID, datetime]]) -> list[tuple[UUID, datetime]]:
    global _next_check
    if not ended or 'boundaries' not in _enabled:
        return ended
    # Only a real reconcile can consume the full-sweep deadline. Idle polls
    # may run every second while reconcile runs just once in 30 seconds.
    now = time.monotonic()
    if now >= _next_check:
        _next_check = now + 900
        return ended
    try:
        with db.transaction():
            stable = set(db.execute(STABLE_SQL, ([b for b, _ in ended],)).fetchall())
        pending = [row for row in ended if row not in stable]
        _counts["unchanged_ends"] += len(ended) - len(pending)
        return pending
    except Exception:
        fallback()
        return ended


def stored_matches(db: Any, broadcast_id: UUID) -> dict[UUID, dict[UUID, tuple]]:
    """Read once per broadcast. Never reuse reviewed, requested or archived sessions."""
    if "matches" not in _enabled:
        return {}
    try:
        with db.transaction():
            rows = db.execute("""
              SELECT m.session_id, m.detection_event_id,m.segment_id,m.revision_id,
                     m.speaker_label,m.excerpt,m.matched_term,m.matched_at
              FROM watch_matches m JOIN watch_sessions s ON s.id=m.session_id
              JOIN live_broadcasts b ON b.id=s.broadcast_id
              WHERE b.id=%s AND b.source_system='assembly.webcast.go.kr'
                AND b.lifecycle_status='LIVE' AND s.status='LIVE'
                AND s.report_summary_requested_at IS NULL
                AND NOT EXISTS (SELECT 1 FROM watch_summary_versions v WHERE v.session_id=s.id)
                AND NOT EXISTS (SELECT 1 FROM watch_matches x
                    JOIN watch_match_official_verifications v ON v.match_id=x.id
                    WHERE x.session_id=s.id)
              """, (broadcast_id,)).fetchall()
        result: dict[UUID, dict[UUID, tuple]] = {}
        for row in rows:
            result.setdefault(row[0], {})[row[3]] = row[1:]
        return result
    except Exception:
        fallback()
        return {}


def identical(previous: dict[UUID, tuple] | None, projected: list[tuple]) -> bool:
    if not previous or len(previous) != len(projected):
        return False
    if len({r[2] for r in projected}) != len(projected):
        return False
    if not all(previous.get(row[2]) == row for row in projected):
        return False
    _counts["unchanged_matches"] += len(projected)
    return True



def project_detections(sessions: list[tuple], turns: list[dict], events: list[tuple]) -> dict:
    """Last event per rule/segment, then first matched segment in each turn."""
    subscribers = {rule: session for session, rule in sessions}
    if len(subscribers) != len(sessions):
        raise ValueError("duplicate session for a broadcast rule")
    by_segment: dict[str, dict] = {}
    for rule, *row in events:
        by_segment.setdefault(str(row[1]), {})[subscribers[rule]] = row

    projected = {session: [] for session, _ in sessions}
    for turn in turns:
        seen = set()
        for segment in turn.get("segment_ids") or []:
            for session, row in by_segment.get(str(segment), {}).items():
                if session in seen:
                    continue
                seen.add(session)
                projected[session].append((
                    row[0], row[1], row[2], turn.get("speaker_label"), turn["text"], row[3], row[4],
                ))
    return projected


def bulk_projection(db: Any, broadcast: UUID, sessions: list[tuple],
                    turns: list[dict]) -> dict | None:
    if "project" not in _enabled or not sessions:
        return None
    try:
        with db.transaction():
            rows = db.execute("""
                SELECT event.rule_id, event.id, event.segment_id, event.revision_id,
                       event.matched_term, event.detected_at
                FROM watch_detection_events event
                WHERE event.rule_id = ANY(%s::uuid[]) AND event.broadcast_id = %s
                ORDER BY event.rule_id, event.detected_at, event.id
                """, ([rule for _, rule in sessions], broadcast)).fetchall()
        result = project_detections(sessions, turns, rows)
        _counts["projected_sessions"] += len(result)
        return result
    except Exception:
        fallback()
        return None


def eligible_boundaries(db: Any, candidates: str) -> tuple[list[tuple], bool]:
    """Pre-filter closed subscribers only. Dispatch rechecks the original session choice."""
    if "eligibility" in _enabled:
        try:
            with db.transaction():
                rows = db.execute(f"""
                    WITH candidates AS ({candidates})
                    SELECT c.id, c.broadcast_id, c.kind, c.occurred_at, c.cutoff_cursor,
                           c.subscriber_id, c.source_system, c.title
                    FROM candidates c
                    JOIN watch_sessions s ON s.broadcast_id=c.broadcast_id
                                         AND s.subscriber_id=c.subscriber_id
                    JOIN watch_topic_episodes e ON e.session_id=s.id
                        AND (e.started_cursor<=c.cutoff_cursor OR e.boundary_id=c.id)
                    JOIN watch_rules r ON r.id=s.rule_id AND r.enabled
                    WHERE e.status IS DISTINCT FROM 'CANCELED'
                      AND e.rule_revision IS NOT DISTINCT FROM r.current_revision
                    GROUP BY 1,2,3,4,5,6,7,8
                    HAVING bool_and(e.status IS NOT DISTINCT FROM 'CLOSED')
                    ORDER BY c.id, c.subscriber_id
                """).fetchall()
            _counts["eligible_subscribers"] += len(rows)
            return rows, True
        except Exception:
            fallback()
    return db.execute(candidates).fetchall(), False


# Only negative decisions are retained. Each sweep still checks dispatch deduplication,
# active episodes, source authority, the effective cutoff and current rule versions.
# Revisions append atomically with source_last_event_cursor. Row versions also catch
# an edited or removed summary with no change in total row count.
_WAIT_VERSION = """
SELECT b.source_last_event_cursor, b.xmin::text, m.xmin::text,
    ARRAY(SELECT ARRAY[u.id::text,u.xmin::text]
          FROM transcript_utterance_summaries u WHERE u.broadcast_id=b.id ORDER BY u.id),
    ARRAY(SELECT ARRAY[d.id::text,d.xmin::text,r.id::text,r.xmin::text,r.current_revision::text,r.enabled::text,r.starts_at::text]
          FROM watch_detection_events d JOIN watch_rules r ON r.id=d.rule_id
          WHERE d.broadcast_id=b.id ORDER BY d.id)
FROM watch_meeting_boundaries m JOIN live_broadcasts b ON b.id=m.broadcast_id
WHERE m.id=%s AND b.id=%s AND b.source_system='assembly.webcast.go.kr'
 AND m.kind='ENDED' AND m.evidence->>'method'='BROADCAST_LIFECYCLE'
 AND b.lifecycle_status='ENDED' AND b.ended_at=m.occurred_at
 AND b.ended_at<now()-interval '24 hours'
 AND NOT EXISTS (SELECT 1 FROM watch_broadcast_signals g
                 WHERE g.broadcast_id=b.id AND g.state='RECESS')
 AND NOT EXISTS (SELECT 1 FROM watch_meeting_boundaries c
                 WHERE c.broadcast_id=b.id AND c.kind='RECESS' AND c.occurred_at>=b.ended_at)
 AND NOT EXISTS (SELECT 1 FROM watch_topic_episodes e
                 JOIN watch_sessions s ON s.id=e.session_id
                 WHERE s.broadcast_id=b.id AND e.status IN ('OPEN','WAITING'))
"""
_waits: dict[UUID, tuple[float, tuple, set]] = {}


def unresolved_subscribers(db: Any, boundary: UUID, broadcast: UUID, cutoff: int) -> set:
    """Return the subscribers whose unchanged historical scope still lacks a summary."""
    if "history" not in _enabled:
        return set()
    try:
        with db.transaction():
            row = db.execute(_WAIT_VERSION, (boundary, broadcast)).fetchone()
        now = time.monotonic()
        if not row or len(row[-1]) + len(row[-2]) > 4096:
            _waits.pop(boundary, None)
            return set()
        version = (cutoff, row)
        cached = _waits.get(boundary)
        if cached and now < cached[0] and version == cached[1]:
            return cached[2]
        _waits.pop(boundary, None)
        if len(_waits) >= 32:
            _waits.pop(next(iter(_waits)))
        blocked: set = set()
        _waits[boundary] = now + 900, version, blocked
        _counts["history_checks"] += 1
        return blocked
    except Exception:
        fallback()
        return set()


def already_waiting(blocked: set, subscriber: UUID) -> bool:
    if subscriber not in blocked:
        return False
    _counts["unchanged_waits"] += 1
    return True
