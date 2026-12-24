from __future__ import annotations

import math
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


class ExecutiveAudioRepository:
    def __init__(self, connection: Any):
        self.connection = connection

    def next_chunk_number(self, broadcast_id: uuid.UUID) -> int:
        row = self.connection.execute(
            "SELECT COALESCE(MAX(chunk_number), -1) + 1 FROM executive_audio_chunks WHERE broadcast_id = %s",
            (broadcast_id,),
        ).fetchone()
        return int(row[0])

    def save_captured(
        self, broadcast_id: uuid.UUID, chunk_number: int, *,
        content_hash: str, raw_path: Path, captured_at: datetime, duration_ms: int,
    ) -> uuid.UUID:
        row = self.connection.execute(
            """
            INSERT INTO executive_audio_chunks (
                id, broadcast_id, chunk_number, content_hash, raw_path,
                captured_at, duration_ms
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (broadcast_id, content_hash) DO UPDATE
            SET raw_path = EXCLUDED.raw_path, updated_at = now()
            RETURNING id
            """,
            (
                uuid.uuid4(), broadcast_id, chunk_number, content_hash,
                str(raw_path), captured_at, duration_ms,
            ),
        ).fetchone()
        return row[0]

    def official_receipts(self, broadcast_id: uuid.UUID, start: datetime, end: datetime) -> list[datetime]:
        rows = self.connection.execute(
            """
            SELECT r.received_at FROM transcript_segments s
            JOIN transcript_segment_revisions r ON r.segment_id = s.id
            JOIN source_document_versions v ON v.id = r.source_document_version_id
            JOIN source_documents d ON d.id = v.source_document_id
            WHERE s.broadcast_id = %s AND d.source_type = 'assembly_caption_message'
              AND s.last_received_at >= %s AND s.first_received_at <= %s
              AND r.received_at BETWEEN %s AND %s AND btrim(r.text) <> ''
            ORDER BY r.received_at
            """, (broadcast_id, start, end, start, end),
        ).fetchall()
        return [row[0] for row in rows]

    def claim_pending(self, broadcast_id: uuid.UUID | None = None) -> dict[str, Any] | None:
        from .caption_policy import audio_allowed
        row = self.connection.execute(
            f"""
            WITH candidate AS (
                SELECT chunk.id, b.media_stream_url,
                       GREATEST(0, (EXTRACT(EPOCH FROM (chunk.captured_at - b.detected_at))
                                  * 1000)::bigint - chunk.duration_ms) AS start_offset_ms
                FROM executive_audio_chunks chunk
                JOIN live_broadcasts b ON b.id = chunk.broadcast_id
                WHERE (%s::uuid IS NULL OR chunk.broadcast_id = %s)
                  AND {audio_allowed('b')}
                  AND ((chunk.transcription_status = 'CAPTURED'
                        AND (chunk.error_type IS NULL OR chunk.updated_at < now() - interval '60 seconds'))
                       OR (chunk.transcription_status = 'PROCESSING'
                           AND chunk.updated_at < now() - interval '6 minutes')
                       OR (chunk.transcription_status = 'FAILED' AND chunk.attempts < 4
                           AND chunk.updated_at < now() - interval '1 minute'))
                ORDER BY chunk.captured_at, chunk.chunk_number
                FOR UPDATE OF chunk SKIP LOCKED LIMIT 1
            )
            UPDATE executive_audio_chunks chunk
            SET transcription_status = 'PROCESSING', attempts = attempts + 1,
                error_type = NULL, updated_at = now()
            FROM candidate WHERE chunk.id = candidate.id
            RETURNING chunk.id, chunk.broadcast_id, chunk.chunk_number,
                      chunk.content_hash, chunk.raw_path, chunk.captured_at,
                      chunk.duration_ms, candidate.start_offset_ms, candidate.media_stream_url
            """,
            (broadcast_id, broadcast_id),
        ).fetchone()
        if not row:
            return None
        return dict(zip(
            (
                "chunk_id", "broadcast_id", "chunk_number", "content_hash",
                "raw_path", "captured_at", "duration_ms", "start_offset_ms", "media_stream_url",
            ),
            row,
            strict=True,
        ))

    def defer(self, chunk_id: uuid.UUID) -> None:
        self.connection.execute(
            """UPDATE executive_audio_chunks SET transcription_status = 'CAPTURED',
               attempts = GREATEST(0, attempts - 1), error_type = 'FREE_STT_WAIT',
               updated_at = now() WHERE id = %s""", (chunk_id,),
        )

    def reserve_free(self, provider: str, model: str, request_id: str, seconds: float) -> bool:
        # Reserve before the network call, including timeouts and failed requests.
        self.connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("free-stt:" + provider,))
        rpm, day, hour_audio, day_audio = self.connection.execute(
            """
            SELECT COUNT(*) FILTER (WHERE created_at > now() - interval '1 minute'),
                   COUNT(*) FILTER (WHERE created_at >= date_trunc('day', now(), 'America/Los_Angeles')),
                   COALESCE(SUM(audio_seconds) FILTER (WHERE created_at > now() - interval '1 hour'), 0),
                   COALESCE(SUM(audio_seconds) FILTER (WHERE created_at >
                       CASE WHEN %s = 'cloudflare' THEN date_trunc('day', now(), 'UTC')
                            ELSE now() - interval '24 hours' END), 0)
            FROM audio_usage_events WHERE provider = %s AND created_at > now() - interval '26 hours'
            """, (provider, provider),
        ).fetchone()
        seconds = max(10, math.ceil(seconds))
        if provider == "gemini":
            allowed = rpm < 18 and day < 290 and seconds <= 180
        elif provider == "groq":
            allowed = (rpm < 18 and float(hour_audio) + seconds <= 7000
                       and float(day_audio) + seconds <= 28000 and self.connection.execute(
                           "SELECT count(*) < 1950 FROM audio_usage_events WHERE provider = 'groq' "
                           "AND created_at > now() - interval '24 hours'"
                       ).fetchone()[0])
        elif provider == "cloudflare":
            seconds = 60 * math.ceil(seconds / 60)
            allowed = float(day_audio) + seconds <= 12000
        else:
            return False
        return allowed and self.record_usage(provider=provider, request_id=request_id,
                                             model=model, audio_seconds=seconds, cost_usd=0)

    def complete(
        self, chunk_id: uuid.UUID, *, provider: str, model: str,
        transcript_payload: dict[str, Any], usage_metadata: dict[str, Any],
    ) -> None:
        from psycopg.types.json import Jsonb

        self.connection.execute(
            """
            UPDATE executive_audio_chunks
            SET transcription_status = 'TRANSCRIBED', provider = %s, model = %s,
                transcript_payload = %s, usage_metadata = %s,
                error_type = NULL, updated_at = now()
            WHERE id = %s
            """,
            (provider, model, Jsonb(transcript_payload), Jsonb(usage_metadata), chunk_id),
        )

    def fail(self, chunk_id: uuid.UUID, error_type: str) -> None:
        self.connection.execute(
            """
            UPDATE executive_audio_chunks
            SET transcription_status = 'FAILED', error_type = %s, updated_at = now()
            WHERE id = %s
            """,
            (error_type[:120], chunk_id),
        )

    def record_usage(
        self, *, provider: str, request_id: str, model: str,
        audio_seconds: float, cost_usd: float,
    ) -> bool:
        row = self.connection.execute(
            """
            INSERT INTO audio_usage_events (
                provider, request_id, model, usage_month, audio_seconds, cost_usd
            ) VALUES (%s, %s, %s, date_trunc('month', now())::date, %s, %s)
            ON CONFLICT (provider, request_id) DO NOTHING
            RETURNING request_id
            """,
            (provider, request_id, model, audio_seconds, cost_usd),
        ).fetchone()
        return row is not None

    def monthly_usage(self, provider: str = "mistral") -> dict[str, float | int]:
        row = self.connection.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(audio_seconds), 0), COALESCE(SUM(cost_usd), 0)
            FROM audio_usage_events
            WHERE provider = %s
              AND usage_month = date_trunc('month', now())::date
            """,
            (provider,),
        ).fetchone()
        return {
            "request_count": int(row[0]),
            "audio_seconds": float(row[1]),
            "cost_usd": float(row[2]),
        }
