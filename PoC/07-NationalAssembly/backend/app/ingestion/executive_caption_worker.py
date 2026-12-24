from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..adapters.national_assembly.base import SourcePayload
from ..db.executive_audio_repository import ExecutiveAudioRepository
from ..db.live_repository import CaptionRevision
from ..db.schedule_repository import SourceVersionInput
from ..services import caption_gaps
from ..services.free_transcription import FreeTranscriber
from ..storage.raw_store import RawStore


PARSER_VERSION = "ai-audio-transcription/2.0"
MAX_AUDIO_WORKERS = 4


def capture_hls_audio(stream_url: str, target: Path, duration_seconds: int) -> None:
    completed = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-i", stream_url, "-t", str(duration_seconds), "-vn", "-ac", "1",
            "-ar", "16000", "-b:a", "32k", "-f", "mp3", str(target),
        ],
        check=False,
        timeout=duration_seconds + 45,
        capture_output=True,
    )
    if completed.returncode != 0 or not target.exists() or target.stat().st_size < 512:
        raise RuntimeError("KTV audio capture failed")


def start_hls_segmenter(
    stream_url: str, directory: Path, *, chunk_seconds: int, start_number: int,
) -> subprocess.Popen[bytes]:
    pattern = directory / "chunk-%06d.mp3"
    return subprocess.Popen(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-i", stream_url, "-vn", "-ac", "1", "-ar", "16000",
            "-b:a", "32k", "-f", "segment", "-segment_time", str(chunk_seconds),
            "-segment_format", "mp3", "-reset_timestamps", "1",
            "-segment_start_number", str(start_number), str(pattern),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def completed_segment_paths(directory: Path, *, segmenter_running: bool) -> list[Path]:
    paths = sorted(directory.glob("chunk-*.mp3"))
    return paths[:-1] if segmenter_running and paths else paths


def segment_number(path: Path) -> int:
    return int(path.stem.rsplit("-", 1)[1])


def segment_directory_signature(directory: Path) -> tuple[tuple[str, int, int], ...]:
    signature: list[tuple[str, int, int]] = []
    for path in sorted(directory.glob("chunk-*.mp3")):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        signature.append((path.name, stat.st_size, stat.st_mtime_ns))
    return tuple(signature)


def audio_duration_ms(audio_path: Path, *, fallback_seconds: int) -> int:
    completed = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path),
        ],
        check=False, timeout=15, capture_output=True, text=True,
    )
    try:
        duration_ms = int(round(float(completed.stdout.strip()) * 1000))
    except (TypeError, ValueError):
        duration_ms = 0
    return duration_ms if completed.returncode == 0 and duration_ms > 0 else fallback_seconds * 1000


def store_audio_chunk(
    *, broadcast_id: uuid.UUID, chunk_number: int, stream_url: str,
    audio_path: Path, captured_at: datetime, duration_ms: int,
    raw_dir: Path, repository: ExecutiveAudioRepository,
) -> dict[str, Any]:
    content = audio_path.read_bytes()
    payload = SourcePayload(
        source_key="ai_audio_chunk", content=content, content_type="audio/mpeg",
        retrieved_at=captured_at, source_url=stream_url, http_status=200,
    )
    artifact = RawStore(raw_dir).save(payload, parser_version=PARSER_VERSION)
    chunk_id = repository.save_captured(
        broadcast_id, chunk_number, content_hash=artifact.content_hash,
        raw_path=artifact.content_path, captured_at=captured_at,
        duration_ms=duration_ms,
    )
    return {"chunk_id": chunk_id, "content_hash": artifact.content_hash,
            "raw_path": artifact.content_path, "duplicate": artifact.duplicate}


def persist_transcription(
    *, chunk: dict[str, Any], result: Any, stream_url: str,
    live_repository: Any, audio_repository: ExecutiveAudioRepository,
    model: str,
    continuation_speaker: str | None = None,
) -> int:
    broadcast_id = chunk["broadcast_id"]
    chunk_number = int(chunk["chunk_number"])
    base_offset = int(
        chunk.get("start_offset_ms", chunk_number * int(chunk["duration_ms"]))
    )
    provider = result.usage_metadata.get("provider", "mistral")
    received_at = datetime.now(timezone.utc)
    captured_at = chunk.get("captured_at")
    inserted = 0
    source = SourceVersionInput(
        source_type="ai_audio_transcription", source_url=stream_url,
        content_hash=hashlib.sha256(
            json.dumps(result.response_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        raw_path=Path(chunk["raw_path"]), retrieved_at=received_at,
        parser_version=PARSER_VERSION, content_type="application/json",
        metadata={"chunk_number": chunk_number, "audio_content_hash": chunk["content_hash"]},
    )
    first_source_speaker = str(result.segments[0]["speaker"]) if result.segments else ""
    speaker_map = ({first_source_speaker: continuation_speaker}
                   if continuation_speaker and first_source_speaker else {})
    for index, segment in enumerate(result.segments):
        source_speaker = str(segment["speaker"])
        speaker = (speaker_map.get(source_speaker) or f"chunk-{chunk_number}:{source_speaker}") if source_speaker else None
        event_time = (captured_at - timedelta(milliseconds=chunk["duration_ms"])
                      + timedelta(seconds=segment["start_seconds"])) if captured_at else received_at
        _, created = live_repository.append_caption_revision(
            broadcast_id,
            CaptionRevision(
                source_segment_id=f"stt-{chunk_number:06d}-{index:04d}",
                text=segment["text"], speaker_label=speaker, is_final=True,
                received_at=event_time,
                start_offset_ms=base_offset + int(segment["start_seconds"] * 1000),
                end_offset_ms=base_offset + int(segment["end_seconds"] * 1000),
                source_payload={
                    "audio_content_hash": chunk["content_hash"],
                    "chunk_number": chunk_number,
                    "transcription_provider": provider,
                    "transcription_model": model,
                    "speaker_segments": [{
                        "speaker": speaker, "text": segment["text"],
                    }],
                },
                source=source,
            ),
        )
        inserted += int(created)
    audio_repository.complete(
        chunk["chunk_id"], provider=provider, model=model,
        transcript_payload=result.response_payload,
        usage_metadata=result.usage_metadata,
    )
    if "provider" in result.usage_metadata:
        return inserted  # Free calls are booked atomically before submission.
    audio_repository.record_usage(
        provider=provider, request_id=result.usage_metadata["request_id"],
        model=model, audio_seconds=result.usage_metadata["audio_seconds"],
        cost_usd=result.usage_metadata["cost_usd"],
    )
    return inserted


def process_pending(settings: Any, client: FreeTranscriber) -> bool:
    from ..db.connection import connect
    from ..db.live_repository import LiveRepository

    def reserve(provider: str, model: str, request_id: str, duration: float) -> bool:
        with connect(settings.database_url) as connection:
            return ExecutiveAudioRepository(connection).reserve_free(provider, model, request_id, duration)

    with connect(settings.database_url) as connection:
        chunk = ExecutiveAudioRepository(connection).claim_pending()
    if not chunk:
        return False
    try:
        path = Path(chunk["raw_path"])
        if caption_gaps.silent(path):
            with connect(settings.database_url) as connection:
                ExecutiveAudioRepository(connection).complete(
                    chunk["chunk_id"], provider="local", model="silence-gate",
                    transcript_payload={}, usage_metadata={"reason": "SILENCE", "cost_usd": 0},
                )
            return True
        result = client.transcribe(path.read_bytes(), chunk["duration_ms"] / 1000, reserve)
        with connect(settings.database_url) as connection:
            audio = ExecutiveAudioRepository(connection)
            if result is None:
                audio.defer(chunk["chunk_id"])
                return False
            inserted = persist_transcription(
                chunk=chunk, result=result, stream_url=chunk["media_stream_url"],
                live_repository=LiveRepository(connection), audio_repository=audio,
                model=result.usage_metadata["model"],
            )
        print(json.dumps({"event": "executive.audio.progress",
                          "broadcast_id": str(chunk["broadcast_id"]),
                          "provider": result.usage_metadata["provider"],
                          "transcript_segments": inserted}), flush=True)
    except Exception as exc:
        with connect(settings.database_url) as connection:
            ExecutiveAudioRepository(connection).fail(chunk["chunk_id"], type(exc).__name__)
        print(json.dumps({"event": "executive.audio.failed", "error": type(exc).__name__}), flush=True)
    return True


def recess_window(connection: Any, broadcast_id: uuid.UUID, start: datetime,
                  end: datetime, now: datetime, closing: bool) -> str:
    """Keep transitions and stale signals. Drop only confirmed full recess windows."""
    row = connection.execute(
        """SELECT s.observed_at FROM watch_broadcast_signals s
           JOIN live_broadcasts b ON b.id=s.broadcast_id
           WHERE b.id=%s AND b.lifecycle_status='LIVE' AND s.state='RECESS'
             AND b.source_system='assembly.webcast.go.kr'
             AND b.last_seen_at < %s
             AND (b.last_official_caption_received_at IS NULL OR b.last_official_caption_received_at < %s)
             AND EXISTS (SELECT 1 FROM watch_meeting_boundaries m
                         WHERE m.broadcast_id=b.id AND m.kind='RECESS'
                           AND m.evidence->>'method'='OFFICIAL_STATUS'
                           AND m.occurred_at BETWEEN b.last_seen_at AND %s)""",
        (broadcast_id, start, start, start),
    ).fetchone()
    if not row or not timedelta(0) <= now-row[0] <= timedelta(seconds=75):
        return "KEEP"
    if row[0] >= end:
        return "PAUSE"
    return "WAIT" if not closing and now-end < timedelta(seconds=40) else "KEEP"


def queue_gaps(path: Path, claim: dict[str, Any], settings: Any, *, closing: bool) -> int | None:
    """None keeps the file in the rolling buffer until the trailing gap is decidable."""
    from ..db.connection import connect

    broadcast_id = claim["broadcast_id"]
    now = datetime.now(timezone.utc)
    end = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    duration = audio_duration_ms(path, fallback_seconds=settings.executive_audio_chunk_seconds)
    start = end - timedelta(milliseconds=duration)
    windows = [(start, end)]
    if claim["institution"] == "LEGISLATURE":
        with connect(settings.database_url) as connection:
            from ..db.caption_policy import audio_allowed
            if not connection.execute(
                f"SELECT 1 FROM live_broadcasts b WHERE id=%s AND {audio_allowed('b')}",
                (broadcast_id,),
            ).fetchone():
                return 0
            action = recess_window(connection, broadcast_id, start, end, now, closing)
            if action == "PAUSE":
                return 0
            if action == "WAIT":
                return None
            receipts = ExecutiveAudioRepository(connection).official_receipts(
                broadcast_id, start - caption_gaps.GRACE, now,
            )
        if not closing and now - end < caption_gaps.GRACE and (not receipts or receipts[-1] < end):
            # No need to delay a continuing outage beyond the first 45 seconds.
            if now - (receipts[-1] if receipts else claim["detected_at"]) < caption_gaps.GRACE:
                return None
        windows = caption_gaps.uncovered(start, end, claim["detected_at"], now, receipts, closing=closing)
    for lo, hi in windows:
        audio_path = path
        if (lo, hi) != (start, end):
            audio_path = path.parent / "missing.mp3"
            caption_gaps.clip(path, audio_path, (lo - start).total_seconds(), (hi - lo).total_seconds())
        with connect(settings.database_url) as connection:
            repo = ExecutiveAudioRepository(connection)
            store_audio_chunk(
                broadcast_id=broadcast_id, chunk_number=repo.next_chunk_number(broadcast_id),
                stream_url=claim["media_stream_url"], audio_path=audio_path, captured_at=hi,
                duration_ms=max(1, round((hi - lo).total_seconds() * 1000)),
                raw_dir=settings.raw_data_dir, repository=repo,
            )
        if audio_path != path:
            audio_path.unlink()
    return len(windows)


def capture_broadcast(claim: dict[str, Any], *, settings: Any, worker_id: str) -> dict[str, Any]:
    from ..db.connection import connect
    from ..db.live_repository import LiveRepository

    broadcast_id = claim["broadcast_id"]
    stream_url = str(claim["media_stream_url"])
    chunk_seconds = max(20, min(int(settings.executive_audio_chunk_seconds), 180))
    if claim["institution"] == "LEGISLATURE":
        chunk_seconds = min(chunk_seconds, 60)
    captured = 0
    retry = True
    terminal_failure = False
    segmenter: subprocess.Popen[bytes] | None = None
    try:
        with connect(settings.database_url) as connection:
            start_number = ExecutiveAudioRepository(connection).next_chunk_number(broadcast_id)
        with tempfile.TemporaryDirectory(prefix="ktv-audio-") as temporary:
            segment_dir = Path(temporary)
            resume_post_processing = claim.get("lifecycle_status") == "ENDED"
            if not resume_post_processing:
                segmenter = start_hls_segmenter(
                    stream_url, segment_dir, chunk_seconds=chunk_seconds,
                    start_number=start_number,
                )
            next_heartbeat = 0.0
            next_check = 0.0
            live_ended = resume_post_processing
            segmenter_stalled = False
            stalled_after_seconds = max(chunk_seconds * 2 + 30, 150)
            last_segment_signature = segment_directory_signature(segment_dir)
            last_segment_progress_at = time.monotonic()
            if resume_post_processing:
                retry = False
            while True:
                running = segmenter is not None and segmenter.poll() is None
                segmenter_stalled = False
                if running:
                    signature = segment_directory_signature(segment_dir)
                    if signature != last_segment_signature:
                        last_segment_signature = signature
                        last_segment_progress_at = time.monotonic()
                    elif time.monotonic() - last_segment_progress_at >= stalled_after_seconds:
                        idle_seconds = int(time.monotonic() - last_segment_progress_at)
                        segmenter.terminate()
                        try:
                            segmenter.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            segmenter.kill()
                            segmenter.wait(timeout=5)
                        running = False
                        segmenter_stalled = True
                        print(json.dumps({
                            "event": "executive.audio.segmenter_stalled",
                            "broadcast_id": str(broadcast_id),
                            "idle_seconds": idle_seconds,
                        }), flush=True)
                if not live_ended and time.monotonic() >= next_heartbeat:
                    next_heartbeat = time.monotonic() + 3
                    with connect(settings.database_url) as connection:
                        repo = LiveRepository(connection)
                        if claim["institution"] == "LEGISLATURE":
                            # Also runs when the monitor temporarily reports no subtitle URL.
                            repo.mark_official_caption_timeout(broadcast_id)
                        alive = repo.heartbeat_audio_fallback(
                            broadcast_id, worker_id, chunk_seconds + 120, stream_url=stream_url,
                        )
                    if not alive:
                        live_ended = True
                        retry = False
                        if running:
                            segmenter.terminate()
                            try:
                                segmenter.wait(timeout=15)
                            except subprocess.TimeoutExpired:
                                segmenter.kill()
                                segmenter.wait(timeout=5)
                        running = False

                if not running or time.monotonic() >= next_check:
                    next_check = time.monotonic() + 3
                    for path in completed_segment_paths(segment_dir, segmenter_running=running):
                        if path.stat().st_size < 512:
                            path.unlink()
                            continue
                        queued = queue_gaps(path, claim, settings, closing=not running)
                        if queued is None:
                            break
                        captured += queued
                        path.unlink()

                if live_ended:
                    break
                if not running:
                    raise RuntimeError("Audio segmenter stalled" if segmenter_stalled else "Audio segmenter stopped")
                time.sleep(0.5)
    finally:
        if segmenter is not None and segmenter.poll() is None:
            segmenter.terminate()
            try:
                segmenter.wait(timeout=10)
            except subprocess.TimeoutExpired:
                segmenter.kill()
        with connect(settings.database_url) as connection:
            lifecycle_row = connection.execute(
                "SELECT lifecycle_status FROM live_broadcasts WHERE id = %s",
                (broadcast_id,),
            ).fetchone()
            if lifecycle_row and lifecycle_row[0] == "LIVE":
                retry = True
            if lifecycle_row and lifecycle_row[0] == "ENDED":
                unresolved = connection.execute(
                    """
                    SELECT
                      COUNT(*) FILTER (WHERE transcription_status <> 'TRANSCRIBED'),
                      COUNT(*) FILTER (
                        WHERE transcription_status IN ('CAPTURED', 'PROCESSING')
                          OR (transcription_status = 'FAILED' AND attempts < 4)
                      )
                    FROM executive_audio_chunks WHERE broadcast_id = %s
                    """,
                    (broadcast_id,),
                ).fetchone()
                if int(unresolved[0]) > 0:
                    retry = int(unresolved[1]) > 0
                    terminal_failure = not retry
                else:
                    retry = False
            LiveRepository(connection).release_audio_fallback(
                broadcast_id, worker_id, retry=retry, failed=terminal_failure,
            )
    return {
        "broadcast_id": str(broadcast_id), "captured": captured,
        "retry": retry, "terminal_failure": terminal_failure,
    }


def main() -> None:
    from ..config import get_settings
    from ..db.connection import connect
    from ..db.live_repository import LiveRepository
    from ..db.migrate import apply_migrations

    parser = argparse.ArgumentParser(description="Capture and transcribe audio only while official captions are unavailable")
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--lease-seconds", type=int, default=180)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--workers", type=int, default=MAX_AUDIO_WORKERS)
    args = parser.parse_args()
    if not 1 <= args.workers <= MAX_AUDIO_WORKERS:
        parser.error("workers must be between 1 and 4")
    settings = get_settings()
    client = FreeTranscriber(settings)
    if not client.providers:
        print("stt.no_free_provider audio will remain queued", flush=True)
    apply_migrations(settings.database_url)
    worker_id = f"{socket.gethostname()}:{os.getpid()}:executive-audio"
    def run_claim(claim):
        print(json.dumps({
            "event": "executive.audio.started",
            "broadcast_id": str(claim["broadcast_id"]),
            "lifecycle_status": claim["lifecycle_status"],
        }), flush=True)
        try:
            result = capture_broadcast(claim, settings=settings, worker_id=worker_id)
            print(json.dumps({"event": "executive.audio.completed", **result}), flush=True)
        except Exception as exc:
            print(json.dumps({"event": "executive.audio.error", "error": type(exc).__name__}), flush=True)

    # A separate slot keeps API latency and quota waits off the capture threads.
    with ThreadPoolExecutor(max_workers=args.workers + 1, thread_name_prefix="audio") as pool:
        consumer = None
        futures = set()
        while True:
            if consumer is None or consumer.done():
                if consumer and consumer.exception():
                    print("stt.consumer.error", type(consumer.exception()).__name__, flush=True)
                if client.providers:
                    consumer = pool.submit(process_pending, settings, client)
            futures = {future for future in futures if not future.done()}
            while len(futures) < args.workers:
                with connect(settings.database_url) as connection:
                    claim = LiveRepository(connection).claim_audio_fallback_capture(
                        worker_id, args.lease_seconds,
                    )
                if not claim:
                    break
                futures.add(pool.submit(run_claim, claim))
                if args.once:
                    break
            if args.once:
                return
            time.sleep(max(2.0, min(args.interval, 60.0)))


if __name__ == "__main__":
    main()
