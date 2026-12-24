"""Integration rehearsal for an empty, isolated throwaway database. Uses synthetic inputs only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
from threading import Barrier
from time import monotonic
from uuid import UUID
from types import SimpleNamespace

from app.ingestion.executive_caption_worker import persist_transcription

import psycopg
from psycopg import sql

from app.db.connection import connect
from app.db.executive_audio_repository import ExecutiveAudioRepository
from app.db.live_repository import CaptionRevision, LiveBroadcastObservation, LiveRepository
from app.db.meeting_brief_repository import MeetingBriefRepository
from app.db.migrate import apply_migrations
from app.db.schedule_repository import SourceVersionInput

BODIES = ("행정안전위원회", "법제사법위원회", "예산결산특별위원회", "본회의")
COUNT = 1024
START = datetime.now(timezone.utc) - timedelta(hours=1)
ROLES = ("capture", "processing", "api", "watch")


def dsn(role: str) -> str:
    name = "postgres" if role == "postgres" else "poc07_runtime_" + role
    return f"postgresql://{name}@127.0.0.1:5432/poc07_rehearsal"


def setup() -> None:
    if not __debug__ or set(p.name for p in Path("/sys/class/net").iterdir()) != {"lo"}:
        raise RuntimeError("Requires isolated loopback network and enabled assertions")
    with psycopg.connect(dsn("postgres")) as c:
        if c.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()[0]:
            raise RuntimeError("Requires an empty rehearsal database")
    apply_migrations(dsn("postgres"))
    with psycopg.connect(dsn("postgres")) as c:
        for role in ROLES:
            name = sql.Identifier("poc07_runtime_" + role)
            c.execute(sql.SQL("CREATE ROLE {} LOGIN").format(name))
            c.execute(sql.SQL("GRANT SELECT ON schema_migrations TO {}").format(name))
        c.execute(Path(__file__).with_name("runtime_permissions.sql").read_text())
    for role in ROLES:
        assert apply_migrations(dsn(role)) == []
        with connect(dsn(role)) as c:
            assert c.execute("SELECT NOT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]
            assert not c.execute("SELECT has_table_privilege('schema_migrations','UPDATE')").fetchone()[0]


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def src(i: int, seq: int) -> SourceVersionInput:
    key = f"{i}-{seq}"
    return SourceVersionInput("assembly_caption_message" if seq >= 0 else "rehearsal",
                              f"https://example.invalid/{i}", digest(key), Path(key),
                              START + timedelta(seconds=seq), "test", "application/json", {})


def capture(i: int, gate: Barrier) -> UUID:
    with connect(dsn("capture")) as c:
        live = LiveRepository(c)
        bid = live.observe_broadcast(LiveBroadcastObservation(
            "LEGISLATURE", str(i), BODIES[i], "모의 회의", "AVAILABLE", "wss://example.invalid",
            None, START, src(i, -1), media_stream_url="https://example.invalid/audio"))
    # Release the two-slot pool before waiting for all four committed broadcasts.
    gate.wait(timeout=30)
    with connect(dsn("capture")) as c:
        live = LiveRepository(c)
        assert c.execute("SELECT count(*) FROM live_broadcasts WHERE lifecycle_status='LIVE'").fetchone()[0] == 4
        assert live.claim_caption_capture(f"caption-{i}")
        assert live.claim_audio_fallback_capture("audio")
    gate.wait(timeout=30)
    with connect(dsn("capture")) as c:
        live = LiveRepository(c)
        assert not live.claim_caption_capture("duplicate")
        assert not live.claim_audio_fallback_capture("duplicate")
        assert live.mark_official_caption_timeout(bid)
        assert not live.mark_official_caption_timeout(bid)
        audio = ExecutiveAudioRepository(c)
        chunk = audio.save_captured(bid, 0, content_hash=digest(str(i)), raw_path=Path("fixture"),
                                    captured_at=START, duration_ms=30000)
        job = audio.claim_pending(bid)
        assert job["chunk_id"] == chunk and not audio.claim_pending(bid)
        result = SimpleNamespace(usage_metadata={"provider": "local"}, response_payload={"id": i},
            segments=[{"text": f"STT/{i}", "speaker": "", "start_seconds": 1, "end_seconds": 2}])
        assert persist_transcription(chunk=job, result=result, stream_url=job["media_stream_url"],
                                     live_repository=live, audio_repository=audio, model="test") == 1
        assert c.execute("SELECT last_official_caption_received_at IS NULL FROM live_broadcasts WHERE id=%s",
                         (bid,)).fetchone()[0]
        assert live.mark_official_caption_received(bid) == "RECOVERING"
        c.execute("UPDATE live_broadcasts SET official_caption_recovery_started_at=now()-interval '13 seconds' WHERE id=%s", (bid,))
        assert live.mark_official_caption_received(bid) == "ACTIVE"
        assert live.heartbeat_audio_fallback(bid, "audio")
        assert c.execute("SELECT active_transcript_source,stt_fallback_status FROM live_broadcasts WHERE id=%s",
                         (bid,)).fetchone() == ("OFFICIAL_CAPTION", "IDLE")
    for base in range(0, COUNT, 128):
        gate.wait(timeout=30)
        with connect(dsn("capture")) as c:
            live = LiveRepository(c)
            for n in range(base, min(COUNT, base+128)):
                source = src(i, n)
                revision = CaptionRevision(str(n), f"{i}/{n}", "시험", True, source.retrieved_at, {}, source)
                assert live.append_caption_revision(bid, revision)[1]
                if n % 128 == 0:
                    assert not live.append_caption_revision(bid, revision)[1]
                if n in (511, 512):
                    notice = dict(meeting_external_id=str(i), status_text="정회" if n == 511 else "속개",
                                  is_live=n == 512)
                    live.observe_watch_status([notice], source.retrieved_at, src(i, -n))
                    assert c.execute("SELECT state FROM watch_broadcast_signals WHERE broadcast_id=%s",
                                     (bid,)).fetchone()[0] == ("RECESS" if n == 511 else "LIVE")
    gate.wait(timeout=30)
    with connect(dsn("capture")) as c:
        live = LiveRepository(c)
        assert live.finish_broadcast(bid, datetime.now(timezone.utc))
        assert c.execute("SELECT transition FROM transcript_source_sessions WHERE broadcast_id=%s ORDER BY transition",
                         (bid,)).fetchall() == [("START",), ("STOP",)]
        return bid


def check_report(item: tuple[int, UUID]) -> None:
    i, bid = item
    with connect(dsn("processing")) as c:
        snap = LiveRepository(c).ended_transcript_snapshot(bid)
        assert [s["text"] for s in snap["segments"]] == [f"STT/{i}"] + [f"{i}/{n}" for n in range(COUNT)]
        repo = MeetingBriefRepository(c)
        report = repo.save(bid, digest(str(i)), snap["cursor"], {"title": BODIES[i]},
                           provider="local", model="test", prompt_version="test", usage_metadata={})
        repo.save_finalization(report["brief_id"], {"status": "COMPLETED"})
    for role in ("api", "watch"):
        with connect(dsn(role)) as c:
            saved = MeetingBriefRepository(c).latest(bid)
            assert saved["brief"]["title"] == BODIES[i]
            assert saved["brief"]["finalization"]["status"] == "COMPLETED"


if __name__ == "__main__":
    setup()
    start = monotonic()
    gate = Barrier(len(BODIES))
    with ThreadPoolExecutor(max_workers=len(BODIES)) as workers:
        ids = list(workers.map(lambda i: capture(i, gate), range(len(BODIES))))
        assert len(set(ids)) == len(BODIES)
        list(workers.map(check_report, enumerate(ids)))
    print({"streams": len(ids), "captions": COUNT * len(ids), "stt_segments": len(ids), "reports": len(ids),
           "elapsed_s": round(monotonic() - start, 2), "external_calls": 0})
