from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

import pytest
import requests

from app.db.executive_audio_repository import ExecutiveAudioRepository
from app.ingestion import caption_worker, executive_caption_worker as worker
from app.services import free_transcription as stt
from app.services.caption_gaps import uncovered
from test_official_caption_clock import repo

T = datetime(2026, 12, 14, tzinfo=timezone.utc)


def at(s):
    return T + timedelta(seconds=s)


def test_overlapping_files_cover_missing_interval_only():
    assert uncovered(T, at(60), T, at(80), [at(i) for i in range(0, 81, 10)]) == []
    assert uncovered(T, at(60), T, at(100), [at(10), at(25), at(90)]) == [(at(25), at(60))]
    assert uncovered(at(60), at(120), T, at(130), [at(25), at(90), at(100), at(130)]) == [(at(60), at(90))]
    assert uncovered(T, at(60), T, at(60), []) == [(T, at(60))]
    assert uncovered(T, at(30), T, at(30), [at(20)]) == []
    assert uncovered(T, at(20), T, at(20), [], closing=True) == [(T, at(20))]


def test_quota_exhaustion_and_manual_allowlist(monkeypatch):
    opts = SimpleNamespace(free_stt_providers="gemini,groq,mistral,cloudflare",
                           gemini_api_key="fake", groq_api_key="fake", mistral_api_key="fake")
    client = stt.FreeTranscriber(opts)
    assert client.providers == ["gemini", "groq"]
    post = Mock()
    monkeypatch.setattr(stt, "request", post)
    assert client.transcribe(b"sample", 50, lambda *a: False) is None
    post.assert_not_called()
    opts.free_stt_providers = ""
    assert stt.configured(opts) == []


def test_gemini_timing_and_speaker():
    part = {"audioTranscription": {"text": "회의를 시작합니다.", "speakerLabel": "spk:0",
            "words": [{"startOffset": "0.100s"}, {"endOffset": "1.300s"}]}}
    result = stt.normalize("gemini", {"candidates": [{"content": {"parts": [part]}}]}, 60)
    assert result == [dict(text="회의를 시작합니다.", speaker="spk:0", start_seconds=.1, end_seconds=1.3)]
    with pytest.raises(ValueError):
        stt.normalize("gemini", {"candidates": [{"finishReason": "SAFETY"}]}, 60)


def test_rate_limit_uses_next_free_provider_and_cools_down(monkeypatch):
    opts = SimpleNamespace(free_stt_providers="groq,gemini", gemini_api_key="fake", groq_api_key="fake")
    response = requests.Response()
    response.status_code = 429
    whisper = {"segments": [{"text": "네.", "start": 0, "end": 0.2}]}
    post = Mock(side_effect=[requests.HTTPError(response=response), whisper, whisper])
    monkeypatch.setattr(stt, "request", post)
    client = stt.FreeTranscriber(opts)
    for _ in range(2):
        result = client.transcribe(b"sample", 30, lambda *a: True)
        assert result.usage_metadata["provider"] == "groq"
        assert result.segments[0]["speaker"] == ""
    assert [call.args[0] for call in post.call_args_list] == ["gemini", "groq", "groq"]
    assert stt.normalize("cloudflare", {"success": True, "result": whisper}, 60) == result.segments


def test_official_socket_reopens_even_when_tcp_does_not_disconnect(monkeypatch, tmp_path):
    clock = [0]
    socket = Mock()
    def idle(timeout):
        clock[0] += timeout
        raise TimeoutError()
    socket.recv.side_effect = idle
    repo = Mock()
    repo.caption_url_changed.return_value = False
    monkeypatch.setattr(caption_worker, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(caption_worker, "open_caption_stream", lambda url: nullcontext(socket))
    monkeypatch.setattr("app.db.connection.connect", lambda url: nullcontext(None))
    monkeypatch.setattr("app.db.live_repository.LiveRepository", lambda conn: repo)
    result = caption_worker.capture_broadcast(
        dict(broadcast_id=uuid.uuid4(), external_id="a", caption_websocket_url="wss://example.test"),
        database_url="db", raw_dir=tmp_path, worker_id="w", lease_seconds=45)
    assert clock[0] == 45 and result["retry"]
    repo.release_caption_capture.assert_called_once()


def test_silence_on_supported_stream_never_starts_stt(repo):
    live, bid = repo
    c = live.connection
    c.execute("""UPDATE live_broadcasts SET committee_name='행정안전위원회',
              stt_capture_lease_owner=NULL, stt_capture_lease_expires_at=NULL,
              active_transcript_source='OFFICIAL_CAPTION', official_caption_state='ACTIVE',
              caption_websocket_url='wss://smi.webcast.go.kr/1', stt_fallback_status='IDLE'""")
    assert live.mark_official_caption_timeout(bid)
    assert not live.claim_audio_fallback_capture("worker")
    assert c.execute("SELECT active_transcript_source,official_caption_state FROM live_broadcasts").fetchone()==("OFFICIAL_CAPTION","DEGRADED")
    assert live.mark_official_caption_received(bid) == "ACTIVE"
    assert not live.claim_audio_fallback_capture("worker")
    assert c.execute("SELECT count(*) FROM transcript_source_sessions WHERE transition='START'").fetchone()[0] == 0


def test_no_caption_contract_can_use_stt_until_first_caption(repo):
    live, bid = repo
    c = live.connection
    c.execute("""UPDATE live_broadcasts SET caption_source_status='UNAVAILABLE',
              last_official_caption_received_at=NULL, caption_websocket_url=NULL,
              official_caption_state='UNAVAILABLE',committee_name='본회의',
              stt_capture_lease_owner=NULL, stt_capture_lease_expires_at=NULL""")
    assert live.claim_audio_fallback_capture("worker")["broadcast_id"] == bid
    assert live.heartbeat_audio_fallback(bid, "worker")
    assert live.mark_official_caption_received(bid) == "ACTIVE"
    assert not live.heartbeat_audio_fallback(bid, "worker")


def test_free_queue_and_ledger_survive_end(repo, monkeypatch, tmp_path):
    live, bid = repo
    c = live.connection
    for table in ("executive_audio_chunks", "audio_usage_events"):
        c.execute(f"CREATE TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    c.execute("""UPDATE live_broadcasts SET lifecycle_status='ENDED', caption_source_status='UNAVAILABLE',
              last_official_caption_received_at=NULL, caption_websocket_url=NULL, official_caption_state='UNAVAILABLE'""")
    audio = ExecutiveAudioRepository(c)
    for i in range(290):
        audio.record_usage(provider="gemini", request_id=str(i), model="test", audio_seconds=30, cost_usd=0)
    assert not audio.reserve_free("gemini", "test", "full", 60)
    assert audio.reserve_free("groq", "test", "new", 60)
    assert not audio.reserve_free("groq", "test", "new", 60)
    assert audio.reserve_free("cloudflare", "test", "new", 60)
    assert not audio.reserve_free("mistral", "paid", "never", 60)
    path = tmp_path / "audio.mp3"
    path.write_bytes(b"sample")
    chunk_id = audio.save_captured(bid, 0, content_hash="a"*64, raw_path=path, captured_at=T, duration_ms=30000)
    assert audio.claim_pending()["chunk_id"] == chunk_id
    assert not audio.claim_pending()
    audio.defer(chunk_id)
    assert not audio.claim_pending()
    c.execute("UPDATE executive_audio_chunks SET updated_at=now()-interval '70 seconds'")
    monkeypatch.setattr("app.db.connection.connect", lambda url: nullcontext(c))
    monkeypatch.setattr(worker.caption_gaps, "silent", lambda _: True)
    client = Mock()
    assert worker.process_pending(SimpleNamespace(database_url="test"), client)
    client.transcribe.assert_not_called()
    assert c.execute("SELECT transcription_status,provider FROM executive_audio_chunks").fetchone() == ("TRANSCRIBED","local")
