from __future__ import annotations

import argparse
import json
import os
import socket
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from ..adapters.live_sources import parse_assembly_caption_message
from ..adapters.assembly_caption_transport import (is_regular_caption, parse_regular_caption,
    open_caption_stream, REGULAR_PARSER_VERSION)
from ..adapters.national_assembly.base import AdapterError, SourcePayload
from ..db.live_repository import CaptionRevision
from ..db.schedule_repository import SourceVersionInput
from ..storage.raw_store import RawStore


CAPTION_PARSER_VERSION = "assembly-live-caption/1.0"
MAX_CAPTION_WORKERS = 4


class CaptionRevisionSink(Protocol):
    def append_caption_revision(
        self, broadcast_id: uuid.UUID, revision: CaptionRevision
    ) -> tuple[uuid.UUID, bool]: ...


def persist_caption_message(
    *,
    broadcast_id: uuid.UUID,
    external_id: str,
    source_url: str,
    raw_message: str | bytes,
    received_at: datetime,
    raw_dir: Path,
    sink: CaptionRevisionSink,
) -> dict[str, Any]:
    content = raw_message if isinstance(raw_message, bytes) else raw_message.encode("utf-8")
    regular = is_regular_caption(source_url)
    parser_version = REGULAR_PARSER_VERSION if regular else CAPTION_PARSER_VERSION
    content_type = "text/plain" if regular else "application/json"
    payload = SourcePayload(
        source_key="assembly_caption_message",
        content=content,
        content_type=content_type,
        retrieved_at=received_at,
        source_url=source_url,
        http_status=101,
    )
    artifact = RawStore(raw_dir).save(payload, parser_version=parser_version)
    parsed = (parse_regular_caption(content.decode("utf-8"), source_url, received_at) if regular
              else parse_assembly_caption_message(content.decode("utf-8")))
    if not str(parsed["transcript"] or "").strip():
        raise AdapterError("empty caption")
    speaker_segments = parsed["speaker_segments"]
    speaker_label = None
    if isinstance(speaker_segments, list) and speaker_segments:
        speaker_label = str(speaker_segments[0]["speaker"])
    source = SourceVersionInput(
        source_type="assembly_caption_message",
        source_url=source_url,
        content_hash=artifact.content_hash,
        raw_path=artifact.content_path,
        retrieved_at=received_at,
        parser_version=parser_version,
        content_type=content_type,
        metadata={
            "broadcast_external_id": external_id,
            "source_segment_id": parsed["segment_id"],
            "speech_code": parsed["speech_code"],
        },
    )
    segment_id, inserted = sink.append_caption_revision(
        broadcast_id,
        CaptionRevision(
            source_segment_id=str(parsed["segment_id"]),
            text=str(parsed["transcript"]),
            speaker_label=speaker_label,
            is_final=bool(parsed["is_final"]),
            received_at=received_at,
            source_payload={
                "content_hash": artifact.content_hash,
                "raw_path": str(artifact.content_path),
                "parser_version": parser_version,
                "speaker_segments": speaker_segments,
                "speech_code": parsed["speech_code"],
            },
            source=source,
        ),
    )
    return {
        "segment_id": str(segment_id),
        "source_segment_id": parsed["segment_id"],
        "is_final": parsed["is_final"],
        "revision_inserted": inserted,
        "raw_duplicate": artifact.duplicate,
        "content_hash": artifact.content_hash,
    }


def capture_broadcast(
    claim: dict[str, Any],
    *,
    database_url: str,
    raw_dir: Path,
    worker_id: str,
    lease_seconds: int,
) -> dict[str, Any]:

    from ..db.connection import connect
    from ..db.live_repository import LiveRepository

    broadcast_id = claim["broadcast_id"]
    external_id = str(claim["external_id"])
    source_url = str(claim["caption_websocket_url"])
    stored = duplicates = malformed = 0
    retry = True
    try:
        with open_caption_stream(source_url) as websocket:
            last_new_caption = time.monotonic()
            while True:
                # Ping frames, malformed messages and replayed revisions do not
                # prove this socket is still carrying the meeting.
                if time.monotonic() - last_new_caption >= 45:
                    with connect(database_url) as connection:
                        LiveRepository(connection).mark_official_caption_timeout(broadcast_id)
                    break
                try:
                    message = websocket.recv(timeout=min(15, max(0.1, 45 - (time.monotonic() - last_new_caption))))
                except TimeoutError:
                    with connect(database_url) as connection:
                        repository = LiveRepository(connection)
                        if repository.caption_url_changed(broadcast_id, source_url):
                            break
                        repository.mark_official_caption_timeout(
                            broadcast_id, silence_seconds=45,
                        )
                        if not repository.heartbeat_capture(
                            broadcast_id, worker_id, lease_seconds
                        ):
                            retry = False
                            break
                    continue
                if message is None:
                    break
                received_at = datetime.now(timezone.utc)
                try:
                    with connect(database_url) as connection:
                        repository = LiveRepository(connection)
                        if repository.caption_url_changed(broadcast_id, source_url):
                            break
                        result = persist_caption_message(
                            broadcast_id=broadcast_id,
                            external_id=external_id,
                            source_url=source_url,
                            raw_message=message,
                            received_at=received_at,
                            raw_dir=raw_dir,
                            sink=repository,
                        )
                        alive = repository.heartbeat_capture(
                            broadcast_id, worker_id, lease_seconds
                        )
                    stored += int(result["revision_inserted"])
                    if result["revision_inserted"]:
                        last_new_caption = time.monotonic()
                    duplicates += int(not result["revision_inserted"])
                    if not alive:
                        retry = False
                        break
                except (AdapterError, UnicodeDecodeError):
                    malformed += 1
    except Exception:
        # A connection-level failure never reaches recv(), so it must also
        # mark the caption feed degraded without requesting an audio transcription.
        try:
            with connect(database_url) as connection:
                LiveRepository(connection).mark_official_caption_timeout(
                    broadcast_id, silence_seconds=45,
                )
        except Exception:
            pass
        raise
    finally:
        with connect(database_url) as connection:
            LiveRepository(connection).release_caption_capture(
                broadcast_id, worker_id, retry=retry
            )
    return {
        "broadcast_id": str(broadcast_id),
        "stored": stored,
        "duplicates": duplicates,
        "malformed": malformed,
        "retry": retry,
    }


def main() -> None:
    from ..config import get_settings
    from ..db.connection import connect
    from ..db.live_repository import LiveRepository
    from ..db.migrate import apply_migrations

    parser = argparse.ArgumentParser(description="Capture official Assembly LIVE captions")
    parser.add_argument("--workers", type=int, default=MAX_CAPTION_WORKERS)
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument("--lease-seconds", type=int, default=45)
    args = parser.parse_args()
    if not 1 <= args.workers <= MAX_CAPTION_WORKERS:
        parser.error(f"workers must be between 1 and {MAX_CAPTION_WORKERS}")
    if not 1 <= args.poll_interval <= 30:
        parser.error("poll-interval must be between 1 and 30 seconds")
    if not 30 <= args.lease_seconds <= 300:
        parser.error("lease-seconds must be between 30 and 300")

    settings = get_settings()
    apply_migrations(settings.database_url)
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    futures: set[Future[dict[str, Any]]] = set()
    with ThreadPoolExecutor(max_workers=args.workers, thread_name_prefix="caption") as executor:
        while True:
            completed = {future for future in futures if future.done()}
            for future in completed:
                futures.remove(future)
                try:
                    print(json.dumps(future.result(), ensure_ascii=False), flush=True)
                except Exception as exc:
                    print(json.dumps({
                        "event": "capture.error",
                        "error": type(exc).__name__,
                        "detail": str(exc)[:240],
                    }), flush=True)
            while len(futures) < args.workers:
                with connect(settings.database_url) as connection:
                    claim = LiveRepository(connection).claim_caption_capture(
                        worker_id, args.lease_seconds
                    )
                if claim is None:
                    break
                futures.add(executor.submit(
                    capture_broadcast,
                    claim,
                    database_url=settings.database_url,
                    raw_dir=settings.raw_data_dir,
                    worker_id=worker_id,
                    lease_seconds=args.lease_seconds,
                ))
            time.sleep(args.poll_interval)


if __name__ == "__main__":
    main()
