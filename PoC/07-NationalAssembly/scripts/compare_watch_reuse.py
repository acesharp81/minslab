"""One bounded, read-only comparison. Never start a worker or enqueue notifications."""
import json
import os
import time
from datetime import datetime, timezone
from unittest.mock import patch
from app.db.watch_lifecycle_repository import WatchLifecycleRepository
from collections import Counter
from typing import Any
import psycopg
from app.db import watch_reuse
from app.db.watch_repository import WatchRepository


class Projection:
    """Use the same input twice, applying proposed writes only to local memory."""
    def __init__(self, db: Any, prior: dict):
        self.db = db
        self.rows = {k:list(v) for k,v in prior.items()}
        self.counts = {}
        self.writes = 0

    def transaction(self):
        return self.db.transaction()

    def execute(self, query, args=()):
        sql = " ".join(query.split())
        if sql.startswith("SELECT "):
            return self.db.execute(query, args)
        if sql == "DELETE FROM watch_matches WHERE session_id = %s":
            self.writes += len(self.rows.get(args[0], []))
            self.rows[args[0]]=[]
        elif sql.startswith("INSERT INTO watch_matches ("):
            self.rows[args[1]].append(args[2:])
            self.writes += 1
        elif sql.startswith("UPDATE watch_sessions SET match_count = %s"):
            self.counts[args[1]]=args[0]
        else:
            raise RuntimeError("Unexpected statement, no writes allowed")

    def result(self):
        return {k:Counter(v) for k,v in self.rows.items() if v},self.counts


def compare(db):
    ids = [r[0] for r in db.execute("""SELECT DISTINCT b.id
            FROM live_broadcasts b JOIN watch_sessions s ON s.broadcast_id=b.id
            JOIN watch_topic_episodes e ON e.session_id=s.id
            WHERE b.lifecycle_status='ENDED' AND b.ended_at<now()-interval '24 hours'""")]
    matches = db.execute(watch_reuse.STABLE_SQL, (ids,)).fetchall()
    for bid, ended in matches:
        expected = db.execute("""SELECT coalesce(max(r.event_cursor),0)
            FROM transcript_segment_revisions r JOIN transcript_segments s ON s.id=r.segment_id
            WHERE s.broadcast_id=%s AND r.received_at<=%s""",(bid,ended)).fetchone()[0]
        stored = db.execute("SELECT source_last_event_cursor FROM live_broadcasts WHERE id=%s",(bid,)).fetchone()[0]
        if expected != stored:
            raise RuntimeError("boundary mismatch")
    stats = Counter(checked_ends=len(matches))
    broadcasts = db.execute("""SELECT id FROM live_broadcasts WHERE lifecycle_status='LIVE'
                    AND source_system='assembly.webcast.go.kr' ORDER BY detected_at DESC LIMIT 4""").fetchall()
    for (bid,) in broadcasts:
        prior = {}
        for row in db.execute("""SELECT m.session_id,m.detection_event_id,m.segment_id,m.revision_id,
            m.speaker_label,m.excerpt,m.matched_term,m.matched_at FROM watch_matches m
            JOIN watch_sessions s ON m.session_id=s.id WHERE s.broadcast_id=%s""",(bid,)):
            prior.setdefault(row[0],[]).append(row[1:])
        old,new = Projection(db,prior),Projection(db,prior)
        watch_reuse._enabled=set()
        a=WatchRepository(old).rebuild_bundle_matches(bid)
        watch_reuse._enabled=set(watch_reuse.FLAGS)
        b=WatchRepository(new).rebuild_bundle_matches(bid)
        if a!=b or old.result()!=new.result() or watch_reuse._disabled:
            raise RuntimeError("projection mismatch")
        stats.update(broadcasts=1, sessions=len(new.counts), matches=b,
                     old_writes=old.writes,new_writes=new.writes)
    # A failed equivalence check never changes notification history.
    previous = None
    for label, flags in (("original", set()), ("batch", watch_reuse.FLAGS), ("repeat", watch_reuse.FLAGS)):
        watch_reuse._enabled = set(flags)
        life = WatchLifecycleRepository(db)
        started = time.monotonic()
        with patch.object(life, "dispatch", return_value=True) as sent, \
                patch.object(WatchRepository, "prune_notification_history", return_value=0):
            life.finalize_boundaries(datetime.now(timezone.utc))
        stats[label + "_ms"] = round((time.monotonic() - started) * 1000)
        calls = sent.call_args_list
        if (previous is not None and previous != calls) or watch_reuse._disabled:
            raise RuntimeError("boundary comparison failed")
        previous = calls
    stats["would_dispatch"] = len(previous)
    stats["unchanged_waits"] = watch_reuse._counts["unchanged_waits"]
    stats["projected_sessions"] = watch_reuse._counts["projected_sessions"]
    return dict(stats)


if __name__ == '__main__':
    dsn=os.environ['DATABASE_URL'].replace('postgresql+psycopg://','postgresql://')
    with psycopg.connect(dsn,connect_timeout=4,options="-c default_transaction_read_only=on") as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout='2s'")
        db.execute("SET LOCAL lock_timeout='100ms'")
        db.execute("SET LOCAL idle_in_transaction_session_timeout='12s'")
        if db.execute('SHOW transaction_read_only').fetchone()[0]!='on':
            raise RuntimeError("requires a read-only snapshot")
        print(json.dumps(compare(db)),flush=True)
        db.rollback()
