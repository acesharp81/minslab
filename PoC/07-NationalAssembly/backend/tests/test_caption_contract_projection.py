"""Compare live snapshots, live events and ended meeting sources without network calls."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.db.live_repository import CaptionRevision, LiveBroadcastObservation, LiveRepository
from app.db.schedule_repository import SourceVersionInput
from test_official_caption_clock import repo


def test_only_unsupported_meeting_uses_stt_and_keeps_raw_versions(repo):
    r, _ = repo
    c = r.connection
    # Shadow all writable tables in the disposable test schema.
    for name in ("source_documents", "source_document_versions", "live_broadcast_source_versions",
                 "transcript_segments", "transcript_segment_revisions"):
        c.execute(f"CREATE TABLE {name} (LIKE public.{name} INCLUDING ALL)")
    c.execute("CREATE UNIQUE INDEX test_live_key ON live_broadcasts (source_system,external_id)")
    now = datetime(2026, 12, 22, 6, tzinfo=timezone.utc)
    source_url = "https://example.test/broadcast"
    def source(kind, letter):
        return SourceVersionInput(kind, source_url, letter*64, Path("/tmp/sample"), now, "test", "text/plain", {})
    external = str(uuid4())
    def observe(url):
        return r.observe_broadcast(LiveBroadcastObservation(
            "LEGISLATURE", external, "본회의", "시험", "READY_TO_CAPTURE" if url else "UNAVAILABLE",
            url, None, now, source("assembly_live_play", "a"), media_stream_url=source_url))
    bid = observe(None)
    def append(key, kind, letter):
        r.append_caption_revision(bid, CaptionRevision(key, "시험 자막", None, True, now, {}, source(kind,letter)))
    append("stt-000001-0000","ai_audio_transcription","b")
    def check(snapshot, ids):
        assert [s["source_segment_id"] for s in snapshot["segments"]] == ids
    check(r.active_transcript_snapshot(broadcast_id=bid),["stt-000001-0000"])
    assert observe("wss://smi.webcast.go.kr/1") == bid
    append("smi-current","assembly_caption_message","c")
    observe(None)
    check(r.active_transcript_snapshot(broadcast_id=bid), ["smi-current"])
    assert [x["source_segment_id"] for x in r.transcript_events_after(0,broadcast_id=bid)] == ["smi-current"]
    c.execute("UPDATE live_broadcasts SET lifecycle_status='ENDED' WHERE id=%s",(bid,))
    check(r.ended_transcript_snapshot(bid), ["smi-current"])
    assert c.execute("SELECT count(*) FROM transcript_segments WHERE broadcast_id=%s",(bid,)).fetchone()[0]==2
