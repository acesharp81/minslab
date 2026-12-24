from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..domain.scope import NATIONAL_ASSEMBLY_BODIES, TARGET_COMMITTEES
from ..domain.assembly_expansion import meeting_ids, meeting_metadata
from .caption_policy import audio_allowed, transcript_source
from .schedule_repository import SourceVersionInput


@dataclass(frozen=True, slots=True)
class LiveBroadcastObservation:
    institution: str
    external_id: str
    committee_name: str | None
    title: str | None
    caption_source_status: str
    caption_websocket_url: str | None
    thumbnail_url: str | None
    observed_at: datetime
    source: SourceVersionInput
    source_system: str = "assembly.webcast.go.kr"
    media_stream_url: str | None = None


@dataclass(frozen=True, slots=True)
class CaptionRevision:
    source_segment_id: str
    text: str
    speaker_label: str | None
    is_final: bool
    received_at: datetime
    source_payload: dict[str, Any]
    source: SourceVersionInput
    start_offset_ms: int | None = None
    end_offset_ms: int | None = None


class LiveRepository:
    """Persist the server-owned LIVE lifecycle independently of any browser."""

    source_system = "assembly.webcast.go.kr"

    def __init__(self, connection: Any):
        self.connection = connection

    def observe_broadcast(self, observation: LiveBroadcastObservation) -> uuid.UUID:

        document_id = self._upsert_document(
            observation.source, observation.source_system
        )
        version_id = self._upsert_source_version(document_id, observation.source)
        candidate_id = uuid.uuid4()
        row = self.connection.execute(
            """
            INSERT INTO live_broadcasts (
                id, institution, source_system, external_id, committee_name, title,
                lifecycle_status, caption_source_status, detected_at, last_seen_at,
                latest_source_document_version_id, caption_websocket_url, capture_status
                , thumbnail_url, media_stream_url, active_transcript_source,
                official_caption_state, stt_fallback_status
            ) VALUES (%s, %s, %s, %s, %s, %s, 'LIVE', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (source_system, external_id) DO UPDATE SET
                committee_name = EXCLUDED.committee_name,
                title = EXCLUDED.title,
                lifecycle_status = 'LIVE',
                caption_source_status = CASE WHEN live_broadcasts.caption_websocket_url IS NOT NULL
                    THEN 'READY_TO_CAPTURE' ELSE EXCLUDED.caption_source_status END,
                last_seen_at = EXCLUDED.last_seen_at,
                ended_at = NULL,
                latest_source_document_version_id = EXCLUDED.latest_source_document_version_id,
                caption_websocket_url = COALESCE(EXCLUDED.caption_websocket_url, live_broadcasts.caption_websocket_url),
                capture_status = CASE
                    WHEN live_broadcasts.capture_status = 'CAPTURING' THEN 'CAPTURING'
                    WHEN live_broadcasts.caption_websocket_url IS NOT NULL THEN 'READY'
                    ELSE EXCLUDED.capture_status
                END,
                thumbnail_url = COALESCE(EXCLUDED.thumbnail_url, live_broadcasts.thumbnail_url),
                media_stream_url = COALESCE(EXCLUDED.media_stream_url, live_broadcasts.media_stream_url),
                active_transcript_source = CASE
                    WHEN EXCLUDED.caption_websocket_url IS NOT NULL
                         AND live_broadcasts.active_transcript_source = 'AI_STT' THEN 'OFFICIAL_CAPTION'
                    WHEN live_broadcasts.active_transcript_source = 'NONE'
                    THEN EXCLUDED.active_transcript_source
                    ELSE live_broadcasts.active_transcript_source END,
                official_caption_state = CASE
                    WHEN EXCLUDED.caption_websocket_url IS NOT NULL
                         AND live_broadcasts.active_transcript_source = 'AI_STT' THEN 'ACTIVE'
                    WHEN live_broadcasts.active_transcript_source = 'NONE'
                    THEN EXCLUDED.official_caption_state
                    ELSE live_broadcasts.official_caption_state END,
                stt_fallback_status = CASE
                    WHEN EXCLUDED.caption_websocket_url IS NOT NULL
                         AND live_broadcasts.active_transcript_source = 'AI_STT' THEN 'IDLE'
                    WHEN live_broadcasts.active_transcript_source = 'NONE'
                    THEN EXCLUDED.stt_fallback_status
                    ELSE live_broadcasts.stt_fallback_status END,
                review_status = 'PENDING', review_lease_owner = NULL,
                review_lease_expires_at = NULL,
                updated_at = now()
            RETURNING id
            """,
            (
                candidate_id,
                observation.institution,
                observation.source_system,
                observation.external_id,
                observation.committee_name,
                observation.title,
                observation.caption_source_status,
                observation.observed_at,
                observation.observed_at,
                version_id,
                observation.caption_websocket_url,
                (
                    "READY"
                    if observation.caption_websocket_url
                    else "AUDIO_READY"
                    if observation.media_stream_url
                    else "UNAVAILABLE"
                ),
                observation.thumbnail_url,
                observation.media_stream_url,
                (
                    "OFFICIAL_CAPTION"
                    if observation.caption_websocket_url
                    else "AI_STT"
                    if observation.media_stream_url
                    else "NONE"
                ),
                "ACTIVE" if observation.caption_websocket_url else "UNAVAILABLE",
                (
                    "IDLE"
                    if observation.caption_websocket_url
                    else "AUDIO_READY"
                    if observation.media_stream_url
                    else "IDLE"
                ),
            ),
        ).fetchone()
        broadcast_id = row[0]
        self.connection.execute(
            """
            INSERT INTO live_broadcast_source_versions (
                broadcast_id, source_document_version_id, observed_at
            ) VALUES (%s, %s, %s)
            ON CONFLICT (broadcast_id, source_document_version_id) DO NOTHING
            """,
            (broadcast_id, version_id, observation.observed_at),
        )
        return broadcast_id

    def finish_broadcast(self, broadcast_id: uuid.UUID, ended_at: datetime) -> bool:
        row = self.connection.execute(
            """
            UPDATE live_broadcasts
            SET lifecycle_status = 'ENDED', ended_at = %s, last_seen_at = %s,
                capture_status = CASE
                    WHEN institution = 'EXECUTIVE' AND capture_status = 'CAPTURING'
                    THEN 'POST_PROCESSING' ELSE 'COMPLETED' END,
                capture_lease_owner = CASE
                    WHEN institution = 'EXECUTIVE' AND capture_status = 'CAPTURING'
                    THEN capture_lease_owner ELSE NULL END,
                capture_lease_expires_at = CASE
                    WHEN institution = 'EXECUTIVE' AND capture_status = 'CAPTURING'
                    THEN capture_lease_expires_at ELSE NULL END,
                review_status = CASE
                    WHEN institution = 'EXECUTIVE' AND capture_status = 'CAPTURING'
                    THEN 'PENDING' ELSE 'READY' END,
                updated_at = now()
            WHERE id = %s AND lifecycle_status = 'LIVE'
            RETURNING id
            """,
            (ended_at, ended_at, broadcast_id),
        ).fetchone()
        return row is not None

    def observe_watch_status(self, items: list[dict[str, Any]], observed_at: datetime, source: SourceVersionInput) -> None:
        from .watch_lifecycle_repository import WatchLifecycleRepository
        from ..services.watch_lifecycle import official_recess_status
        document_id = self._upsert_document(source, self.source_system)
        version_id = self._upsert_source_version(document_id, source)
        for item in items:
            if not item.get('meeting_external_id') or not official_recess_status(item.get('status_text')):
                continue
            # Recover a mistakenly ended known meeting from explicit official
            # evidence. A new meeting is never fabricated from a pause notice.
            row = self.connection.execute(
                """UPDATE live_broadcasts SET lifecycle_status='LIVE',ended_at=NULL,
                    capture_status=CASE WHEN caption_websocket_url IS NOT NULL THEN 'RETRY_WAIT'
                        WHEN media_stream_url IS NOT NULL THEN 'AUDIO_READY' ELSE 'UNAVAILABLE' END,
                    capture_lease_owner=NULL,capture_lease_expires_at=NULL,
                    review_status='PENDING',review_lease_owner=NULL,review_lease_expires_at=NULL,
                    latest_source_document_version_id=%s,last_seen_at=%s,updated_at=now()
                    WHERE source_system=%s AND external_id=%s AND lifecycle_status='ENDED'
                    RETURNING id""",
                (version_id, observed_at, self.source_system, str(item['meeting_external_id'])),
            ).fetchone()
            if row:
                self.connection.execute(
                    """INSERT INTO live_broadcast_source_versions(broadcast_id,source_document_version_id,observed_at)
                       VALUES(%s,%s,%s) ON CONFLICT DO NOTHING""", (row[0],version_id,observed_at))
        WatchLifecycleRepository(self.connection).observe_official(items, observed_at, version_id)

    def finish_poll(
        self, active_external_ids: Iterable[str], observed_at: datetime
    ) -> int:
        return self.finish_source_poll(
            self.source_system,
            active_external_ids,
            observed_at,
        )

    def finish_source_poll(
        self,
        source_system: str,
        active_external_ids: Iterable[str],
        observed_at: datetime,
    ) -> int:
        active = list(active_external_ids)
        row = self.connection.execute(
            """
            UPDATE live_broadcasts
            SET lifecycle_status = 'ENDED', ended_at = %s,
                capture_status = CASE
                    WHEN institution = 'EXECUTIVE' AND capture_status = 'CAPTURING'
                    THEN 'POST_PROCESSING' ELSE 'COMPLETED' END,
                capture_lease_owner = CASE
                    WHEN institution = 'EXECUTIVE' AND capture_status = 'CAPTURING'
                    THEN capture_lease_owner ELSE NULL END,
                capture_lease_expires_at = CASE
                    WHEN institution = 'EXECUTIVE' AND capture_status = 'CAPTURING'
                    THEN capture_lease_expires_at ELSE NULL END,
                review_status = CASE
                    WHEN institution = 'EXECUTIVE' AND capture_status = 'CAPTURING'
                    THEN 'PENDING' ELSE 'READY' END,
                updated_at = now()
            WHERE source_system = %s AND lifecycle_status = 'LIVE'
              AND NOT (external_id = ANY(%s))
            RETURNING id
            """,
            (observed_at, source_system, active),
        ).fetchall()
        return len(row)

    def claim_caption_capture(
        self, worker_id: str, lease_seconds: int = 45
    ) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            WITH candidate AS (
                SELECT id FROM live_broadcasts
                WHERE lifecycle_status = 'LIVE' AND caption_websocket_url IS NOT NULL
                  AND capture_status IN ('READY', 'RETRY_WAIT', 'CAPTURING')
                  AND (capture_lease_expires_at IS NULL OR capture_lease_expires_at < now())
                  AND (source_system <> 'assembly.webcast.go.kr'
                       OR committee_name = ANY(%s) OR external_id = ANY(%s))
                ORDER BY detected_at
                FOR NO KEY UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE live_broadcasts broadcast
            SET capture_status = 'CAPTURING', capture_lease_owner = %s,
                capture_lease_expires_at = now() + (%s * interval '1 second'),
                updated_at = now()
            FROM candidate WHERE broadcast.id = candidate.id
            RETURNING broadcast.id, broadcast.external_id,
                      broadcast.caption_websocket_url, broadcast.lifecycle_status
            """,
            ([*TARGET_COMMITTEES, *NATIONAL_ASSEMBLY_BODIES], meeting_ids(capture=True),
             worker_id, lease_seconds),
        ).fetchone()
        if not row:
            return None
        return dict(
            zip(
                (
                    "broadcast_id",
                    "external_id",
                    "caption_websocket_url",
                    "lifecycle_status",
                ),
                row,
                strict=True,
            )
        )

    def claim_executive_audio_capture(
        self, worker_id: str, lease_seconds: int = 180
    ) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            WITH candidate AS (
                SELECT id FROM live_broadcasts
                WHERE institution = 'EXECUTIVE'
                  AND source_system = 'ktv.go.kr'
                  AND (
                    (
                      lifecycle_status = 'LIVE'
                      AND media_stream_url IS NOT NULL
                      AND capture_status IN ('AUDIO_READY', 'RETRY_WAIT', 'CAPTURING')
                    )
                    OR (
                      lifecycle_status = 'ENDED'
                      AND capture_status = 'POST_PROCESSING'
                    )
                  )
                  AND (capture_lease_expires_at IS NULL OR capture_lease_expires_at < now())
                ORDER BY (lifecycle_status = 'LIVE') DESC, detected_at
                FOR NO KEY UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE live_broadcasts broadcast
            SET capture_status = CASE
                    WHEN broadcast.lifecycle_status = 'ENDED' THEN 'POST_PROCESSING'
                    ELSE 'CAPTURING'
                END,
                capture_lease_owner = %s,
                capture_lease_expires_at = now() + (%s * interval '1 second'),
                updated_at = now()
            FROM candidate WHERE broadcast.id = candidate.id
            RETURNING broadcast.id, broadcast.external_id,
                      broadcast.media_stream_url, broadcast.lifecycle_status
            """,
            (worker_id, lease_seconds),
        ).fetchone()
        if not row:
            return None
        return dict(
            zip(
                ("broadcast_id", "external_id", "media_stream_url", "lifecycle_status"),
                row,
                strict=True,
            )
        )

    def claim_audio_fallback_capture(
        self, worker_id: str, lease_seconds: int = 180,
    ) -> dict[str, Any] | None:
        row = self.connection.execute(
            f"""
            WITH candidate AS (
                SELECT id FROM live_broadcasts
                WHERE media_stream_url IS NOT NULL
                  AND (
                    (institution = 'EXECUTIVE' AND (
                        (lifecycle_status = 'LIVE' AND capture_status IN ('AUDIO_READY','RETRY_WAIT','CAPTURING'))
                        OR (lifecycle_status = 'ENDED' AND capture_status = 'POST_PROCESSING'
                            AND NOT EXISTS (
                                SELECT 1 FROM executive_audio_chunks a WHERE a.broadcast_id = live_broadcasts.id
                                AND (a.transcription_status IN ('CAPTURED','PROCESSING')
                                     OR (a.transcription_status = 'FAILED' AND a.attempts < 4))
                            ))
                    ))
                    OR
                    (institution = 'LEGISLATURE' AND lifecycle_status = 'LIVE'
                     AND {audio_allowed('live_broadcasts')})
                  )
                  AND (stt_capture_lease_expires_at IS NULL OR stt_capture_lease_expires_at < now())
                  AND (source_system <> 'assembly.webcast.go.kr'
                       OR committee_name = ANY(%s) OR external_id = ANY(%s))
                ORDER BY (active_transcript_source = 'AI_STT') DESC, detected_at
                FOR NO KEY UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE live_broadcasts broadcast
            SET stt_fallback_status = CASE WHEN broadcast.active_transcript_source = 'OFFICIAL_CAPTION'
                                           THEN 'IDLE' ELSE 'CAPTURING' END,
                stt_capture_lease_owner = %s,
                stt_capture_lease_expires_at = now() + (%s * interval '1 second'),
                capture_status = CASE
                    WHEN broadcast.institution = 'EXECUTIVE' AND broadcast.lifecycle_status = 'ENDED' THEN 'POST_PROCESSING'
                    WHEN broadcast.institution = 'EXECUTIVE' THEN 'CAPTURING'
                    ELSE broadcast.capture_status END,
                updated_at = now()
            FROM candidate WHERE broadcast.id = candidate.id
            RETURNING broadcast.id, broadcast.external_id,
                      broadcast.media_stream_url, broadcast.lifecycle_status,
                      broadcast.institution, broadcast.detected_at
            """,
            ([*TARGET_COMMITTEES, *NATIONAL_ASSEMBLY_BODIES], meeting_ids(capture=True),
             worker_id, lease_seconds),
        ).fetchone()
        if not row:
            return None
        return dict(zip(
            ("broadcast_id", "external_id", "media_stream_url", "lifecycle_status", "institution", "detected_at"),
            row, strict=True,
        ))

    def heartbeat_audio_fallback(
        self, broadcast_id: uuid.UUID, worker_id: str, lease_seconds: int = 180,
        *, stream_url: str | None = None,
    ) -> bool:
        row = self.connection.execute(
            f"""
            UPDATE live_broadcasts
            SET stt_capture_lease_expires_at = now() + (%s * interval '1 second'),
                stt_fallback_status = CASE WHEN active_transcript_source = 'OFFICIAL_CAPTION'
                                           THEN 'IDLE' ELSE 'CAPTURING' END,
                updated_at = now()
            WHERE id = %s AND lifecycle_status = 'LIVE'
              AND stt_capture_lease_owner = %s
              AND {audio_allowed('live_broadcasts')}
              AND media_stream_url = COALESCE(%s, media_stream_url)
              AND (source_system <> 'assembly.webcast.go.kr'
                   OR committee_name = ANY(%s) OR external_id = ANY(%s))
            RETURNING id
            """,
            (lease_seconds, broadcast_id, worker_id, stream_url,
             [*TARGET_COMMITTEES, *NATIONAL_ASSEMBLY_BODIES], meeting_ids(capture=True)),
        ).fetchone()
        return row is not None

    def release_audio_fallback(
        self, broadcast_id: uuid.UUID, worker_id: str, *, retry: bool, failed: bool = False,
    ) -> bool:
        row = self.connection.execute(
            """
            UPDATE live_broadcasts
            SET stt_fallback_status = CASE
                    WHEN active_transcript_source = 'OFFICIAL_CAPTION' THEN 'IDLE'
                    WHEN %s THEN 'FAILED'
                    WHEN %s THEN 'RETRY_WAIT'
                    ELSE 'COMPLETED' END,
                stt_capture_lease_owner = NULL,
                stt_capture_lease_expires_at = NULL,
                capture_status = CASE WHEN institution = 'EXECUTIVE' THEN
                    CASE
                      WHEN lifecycle_status = 'ENDED' AND %s THEN 'FAILED'
                      WHEN lifecycle_status = 'ENDED' AND %s THEN 'POST_PROCESSING'
                      WHEN lifecycle_status = 'ENDED' THEN 'COMPLETED'
                      WHEN %s THEN 'RETRY_WAIT' ELSE 'FAILED' END
                    ELSE capture_status END,
                updated_at = now()
            WHERE id = %s AND stt_capture_lease_owner = %s
            RETURNING id
            """,
            (failed, retry, failed, retry, retry, broadcast_id, worker_id),
        ).fetchone()
        return row is not None

    def mark_official_caption_timeout(
        self, broadcast_id: uuid.UUID, silence_seconds: int = 45,
    ) -> bool:
        # A supported caption socket can be quiet during a vote or protest.
        # Signal degraded reception and reconnect without enabling transcription.
        row = self.connection.execute(
            """
            UPDATE live_broadcasts
            SET official_caption_state = 'DEGRADED',
                official_caption_failure_started_at = COALESCE(official_caption_failure_started_at, now()),
                official_caption_recovery_started_at = NULL,
                active_transcript_source = 'OFFICIAL_CAPTION',
                stt_fallback_status = 'IDLE', stt_fallback_started_at = NULL,
                updated_at = now()
            WHERE id = %s AND institution = 'LEGISLATURE' AND lifecycle_status = 'LIVE'
              AND (caption_websocket_url IS NOT NULL OR last_official_caption_received_at IS NOT NULL)
              AND official_caption_state IN ('ACTIVE','RECOVERING')
              AND COALESCE(last_official_caption_received_at, detected_at)
                    <= now() - (%s * interval '1 second')
            RETURNING id
            """,
            (broadcast_id, max(30, int(silence_seconds))),
        ).fetchone()
        return row is not None

    def mark_official_caption_received(
        self, broadcast_id: uuid.UUID, stable_seconds: int = 12,
    ) -> str:
        # Even a single real caption establishes support for this broadcast.
        row = self.connection.execute(
            """
            WITH previous AS (
                SELECT id, active_transcript_source FROM live_broadcasts
                WHERE id = %s FOR NO KEY UPDATE
            )
            UPDATE live_broadcasts b SET last_official_caption_received_at = now(),
                official_caption_state = 'ACTIVE', active_transcript_source = 'OFFICIAL_CAPTION',
                official_caption_recovery_started_at = NULL, official_caption_failure_started_at = NULL,
                stt_fallback_status = CASE WHEN b.stt_fallback_status = 'CAPTURING'
                                           THEN 'STOP_REQUESTED' ELSE 'IDLE' END,
                stt_fallback_started_at = NULL, updated_at = now()
            FROM previous p WHERE b.id=p.id
            RETURNING b.official_caption_state, p.active_transcript_source
            """, (broadcast_id,),
        ).fetchone()
        if row and row[1] == "AI_STT":
            self.connection.execute(
                "INSERT INTO transcript_source_sessions(id,broadcast_id,source_type,transition,reason) "
                "VALUES(%s,%s,'AI_STT','STOP','OFFICIAL_CAPTION_RECOVERED')",
                (uuid.uuid4(), broadcast_id),
            )
        return str(row[0]) if row else "UNAVAILABLE"

    def caption_url_changed(self, broadcast_id: uuid.UUID, source_url: str) -> bool:
        """Release the old socket when the monitored official endpoint changes."""
        return self.connection.execute(
            "SELECT 1 FROM live_broadcasts WHERE id=%s AND lifecycle_status='LIVE' "
            "AND caption_websocket_url IS DISTINCT FROM %s",
            (broadcast_id, source_url),
        ).fetchone() is not None

    def heartbeat_capture(
        self, broadcast_id: uuid.UUID, worker_id: str, lease_seconds: int = 45
    ) -> bool:
        row = self.connection.execute(
            """
            UPDATE live_broadcasts
            SET capture_lease_expires_at = now() + (%s * interval '1 second'),
                updated_at = now()
            WHERE id = %s AND lifecycle_status = 'LIVE'
              AND capture_status = 'CAPTURING' AND capture_lease_owner = %s
              AND (source_system <> 'assembly.webcast.go.kr'
                   OR committee_name = ANY(%s) OR external_id = ANY(%s))
            RETURNING id
            """,
            (lease_seconds, broadcast_id, worker_id,
             [*TARGET_COMMITTEES, *NATIONAL_ASSEMBLY_BODIES], meeting_ids(capture=True)),
        ).fetchone()
        return row is not None

    def release_caption_capture(
        self,
        broadcast_id: uuid.UUID,
        worker_id: str,
        *,
        retry: bool,
        failed: bool = False,
    ) -> bool:
        row = self.connection.execute(
            """
            UPDATE live_broadcasts
            SET capture_status = CASE
                    WHEN lifecycle_status = 'ENDED' AND %s THEN 'FAILED'
                    WHEN lifecycle_status = 'ENDED' AND %s THEN 'POST_PROCESSING'
                    WHEN lifecycle_status = 'ENDED' THEN 'COMPLETED'
                    WHEN %s THEN 'RETRY_WAIT' ELSE 'FAILED'
                END,
                capture_lease_owner = NULL, capture_lease_expires_at = NULL,
                review_status = CASE
                    WHEN lifecycle_status = 'ENDED' AND %s THEN 'FAILED'
                    WHEN lifecycle_status = 'ENDED' AND %s THEN 'PENDING'
                    WHEN lifecycle_status = 'ENDED' THEN 'READY'
                    ELSE review_status
                END,
                reconnect_attempts = reconnect_attempts + CASE WHEN %s THEN 1 ELSE 0 END,
                updated_at = now()
            WHERE id = %s AND capture_lease_owner = %s
            RETURNING id
            """,
            (failed, retry, retry, failed, retry, retry, broadcast_id, worker_id),
        ).fetchone()
        return row is not None

    def append_caption_revision(
        self, broadcast_id: uuid.UUID, revision: CaptionRevision
    ) -> tuple[uuid.UUID, bool]:
        from psycopg.types.json import Jsonb

        source_system_row = self.connection.execute(
            "SELECT source_system FROM live_broadcasts WHERE id = %s",
            (broadcast_id,),
        ).fetchone()
        source_system = (
            source_system_row[0] if source_system_row else self.source_system
        )
        document_id = self._upsert_document(revision.source, source_system)
        source_version_id = self._upsert_source_version(
            document_id, revision.source, authority_status="LIVE"
        )

        segment_row = self.connection.execute(
            """
            INSERT INTO transcript_segments (
                id, broadcast_id, source_segment_id, speaker_label,
                start_offset_ms, end_offset_ms, current_text, is_final,
                first_received_at, last_received_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (broadcast_id, source_segment_id) DO UPDATE SET
                speaker_label = CASE
                    WHEN EXCLUDED.last_received_at < transcript_segments.last_received_at
                      OR (transcript_segments.is_final AND NOT EXCLUDED.is_final)
                    THEN transcript_segments.speaker_label
                    ELSE COALESCE(EXCLUDED.speaker_label, transcript_segments.speaker_label)
                END,
                start_offset_ms = COALESCE(EXCLUDED.start_offset_ms, transcript_segments.start_offset_ms),
                end_offset_ms = COALESCE(EXCLUDED.end_offset_ms, transcript_segments.end_offset_ms),
                current_text = CASE
                    WHEN EXCLUDED.last_received_at < transcript_segments.last_received_at
                      OR (transcript_segments.is_final AND NOT EXCLUDED.is_final)
                    THEN transcript_segments.current_text
                    ELSE EXCLUDED.current_text
                END,
                is_final = transcript_segments.is_final OR EXCLUDED.is_final,
                last_received_at = GREATEST(
                    transcript_segments.last_received_at, EXCLUDED.last_received_at
                ),
                updated_at = now()
            RETURNING id
            """,
            (
                uuid.uuid4(),
                broadcast_id,
                revision.source_segment_id,
                revision.speaker_label,
                revision.start_offset_ms,
                revision.end_offset_ms,
                revision.text,
                revision.is_final,
                revision.received_at,
                revision.received_at,
            ),
        ).fetchone()
        segment_id = segment_row[0]
        content_hash = hashlib.sha256(
            json.dumps(
                {
                    "text": revision.text,
                    "speaker_label": revision.speaker_label,
                    "is_final": revision.is_final,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        inserted = self.connection.execute(
            """
            INSERT INTO transcript_segment_revisions (
                id, segment_id, revision_number, content_hash, text,
                speaker_label, is_final, received_at, source_payload,
                source_document_version_id
            )
            SELECT %s, %s, COALESCE(MAX(revision_number), 0) + 1, %s, %s,
                   %s, %s, %s, %s, %s
            FROM transcript_segment_revisions WHERE segment_id = %s
            ON CONFLICT (segment_id, content_hash) DO NOTHING
            RETURNING id, event_cursor
            """,
            (
                uuid.uuid4(),
                segment_id,
                content_hash,
                revision.text,
                revision.speaker_label,
                revision.is_final,
                revision.received_at,
                Jsonb(revision.source_payload),
                source_version_id,
                segment_id,
            ),
        ).fetchone()
        inserted_cursor = int(inserted[1]) if inserted else 0
        self.connection.execute(
            """
            UPDATE live_broadcasts
            SET last_caption_received_at = GREATEST(last_caption_received_at, %s),
                source_last_event_cursor = GREATEST(
                    source_last_event_cursor, %s
                ),
                updated_at = now()
            WHERE id = %s
            """,
            (revision.received_at, inserted_cursor, broadcast_id),
        )
        if inserted and revision.text.strip() and revision.source.source_type == "assembly_caption_message":
            self.mark_official_caption_received(broadcast_id)
        return segment_id, inserted is not None

    def active_transcript_snapshot(
        self,
        committee_name: str | None = None,
        broadcast_id: uuid.UUID | None = None,
        *, broadcasts_only: bool = False,
    ) -> dict[str, Any]:
        return self._transcript_snapshot(
            committee_name,
            lifecycle_status="LIVE",
            broadcast_id=broadcast_id,
            broadcasts_only=broadcasts_only,
        )

    def recent_transcript_snapshot(
        self, committee_name: str | None = None
    ) -> dict[str, Any]:
        return self._transcript_snapshot(committee_name, lifecycle_status="ENDED")

    def ended_transcript_snapshot(self, broadcast_id: uuid.UUID) -> dict[str, Any]:
        return self.broadcast_transcript_snapshot(
            broadcast_id, lifecycle_status="ENDED"
        )

    def broadcast_transcript_snapshot(
        self,
        broadcast_id: uuid.UUID,
        *,
        lifecycle_status: str,
    ) -> dict[str, Any]:
        return self._transcript_snapshot(
            None,
            lifecycle_status=lifecycle_status,
            broadcast_id=broadcast_id,
        )

    def test_transcript_snapshot(
        self,
        broadcast_id: uuid.UUID,
        *,
        lifecycle_status: str,
    ) -> dict[str, Any]:
        return self._transcript_snapshot(
            None,
            lifecycle_status=lifecycle_status,
            broadcast_id=broadcast_id,
            include_test=True,
        )

    def broadcast_reconciliation_details(
        self, broadcast_id: uuid.UUID, *,
        official_document_id: uuid.UUID | None,
        revision_ids: Iterable[uuid.UUID],
    ) -> dict[uuid.UUID, dict[str, Any]]:
        """Present matches only for current caption revisions and official minutes."""
        current_ids = list(dict.fromkeys(revision_ids))
        if official_document_id is None or not current_ids:
            return {}
        rows = self.connection.execute(
            """
            SELECT reconciliation.transcript_revision_id,
                   reconciliation.reconciliation_status,
                   reconciliation.match_method, reconciliation.match_confidence,
                   revision.text,
                   utterance.id, utterance.sequence_number, utterance.speaker_name,
                   utterance.speaker_role, utterance.text,
                   utterance.source_locator, document.publication_stage,
                   document.authority_status
            FROM transcript_official_reconciliations reconciliation
            JOIN transcript_segment_revisions revision
              ON revision.id = reconciliation.transcript_revision_id
            JOIN transcript_segments segment ON segment.id = revision.segment_id
            JOIN official_transcript_utterances utterance
              ON utterance.id = reconciliation.official_utterance_id
            JOIN official_transcript_documents document
              ON document.id = utterance.document_id
            WHERE segment.broadcast_id = %s
              AND revision.id = ANY(%s)
              AND utterance.document_id = %s
              AND reconciliation.reconciliation_status = 'MATCHED'
            ORDER BY reconciliation.transcript_revision_id,
                     reconciliation.match_confidence DESC NULLS LAST,
                     reconciliation.created_at DESC, reconciliation.id DESC
            """,
            (broadcast_id, current_ids, official_document_id),
        ).fetchall()
        columns = (
            "revision_id",
            "status",
            "match_method",
            "match_confidence",
            "live_text",
            "official_utterance_id",
            "official_sequence_number",
            "official_speaker_name",
            "official_speaker_role",
            "official_text",
            "source_locator",
            "publication_stage",
            "official_authority_status",
        )
        grouped: dict[uuid.UUID, list[dict[str, Any]]] = {}
        for row in rows:
            item = dict(zip(columns, row, strict=True))
            revision_id = item.pop("revision_id")
            item["live_revision_id"] = str(revision_id)
            locator = item.get("source_locator")
            item["source_locator"] = locator if isinstance(locator, dict) else None
            grouped.setdefault(revision_id, []).append(item)
        result: dict[uuid.UUID, dict[str, Any]] = {}
        for revision_id, candidates in grouped.items():
            names = {
                str(item.get("official_speaker_name") or "").strip()
                for item in candidates
            }
            if len(names) != 1 or not next(iter(names)):
                result[revision_id] = {
                    "status": "CONFLICT",
                    "live_revision_id": str(revision_id),
                    "official_speaker_name": None,
                    "official_utterance_id": None,
                }
            else:
                result[revision_id] = candidates[0]
        return result

    def broadcast_part_reconciliation_details(
        self, broadcast_id: uuid.UUID, *,
        official_document_id: uuid.UUID | None,
        revision_ids: Iterable[uuid.UUID],
    ) -> dict[uuid.UUID, dict[int, dict[str, Any]]]:
        """Return current-document matches for individual source speaker pieces."""
        current_ids = list(dict.fromkeys(revision_ids))
        if official_document_id is None or not current_ids:
            return {}
        rows = self.connection.execute(
            """
            SELECT part_match.transcript_revision_id, part_match.source_part_index,
                   part_match.source_text_hash, part_match.match_method,
                   part_match.match_confidence, utterance.id,
                   utterance.sequence_number, utterance.speaker_name,
                   utterance.speaker_role, utterance.text,
                   utterance.source_locator, document.publication_stage,
                   document.authority_status
            FROM transcript_official_part_matches part_match
            JOIN transcript_segment_revisions revision
              ON revision.id = part_match.transcript_revision_id
            JOIN transcript_segments segment ON segment.id = revision.segment_id
            JOIN official_transcript_utterances utterance
              ON utterance.id = part_match.official_utterance_id
             AND utterance.document_id = part_match.official_document_id
            JOIN official_transcript_documents document
              ON document.id = part_match.official_document_id
            WHERE segment.broadcast_id = %s
              AND part_match.transcript_revision_id = ANY(%s)
              AND part_match.official_document_id = %s
              AND utterance.speaker_name IS NOT NULL
            """,
            (broadcast_id, current_ids, official_document_id),
        ).fetchall()
        result: dict[uuid.UUID, dict[int, dict[str, Any]]] = {}
        for row in rows:
            (
                revision_id, index, source_hash, method, confidence,
                utterance_id, sequence, name, role, official_text,
                locator, stage, authority,
            ) = row
            result.setdefault(revision_id, {})[int(index)] = {
                "status": "MATCHED", "source_text_hash": source_hash,
                "match_method": method, "match_confidence": confidence,
                "live_revision_id": str(revision_id),
                "official_utterance_id": utterance_id,
                "official_sequence_number": sequence,
                "official_speaker_name": name, "official_speaker_role": role,
                "official_text": official_text,
                "source_locator": locator if isinstance(locator, dict) else None,
                "publication_stage": stage,
                "official_authority_status": authority,
            }
        return result

    def snapshot_official_source_matches(
        self, broadcast_id: uuid.UUID, official_document_id: uuid.UUID,
        snapshot: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Read existing matches for the exact saved revisions and speaker parts."""
        from ..services.transcript_presentation import expand_source_speaker_segments
        revision_ids = list({uuid.UUID(str(value)) for atom in snapshot.get("atoms", [])
                             for value in atom.get("revision_ids", [])})
        if not revision_ids:
            return []
        records = self.connection.execute(
            """SELECT segment.id, revision.id, revision.text, revision.source_payload
               FROM transcript_segment_revisions revision
               JOIN transcript_segments segment ON segment.id = revision.segment_id
               WHERE segment.broadcast_id = %s AND revision.id = ANY(%s)""",
            (broadcast_id, revision_ids),
        ).fetchall()
        whole = self.broadcast_reconciliation_details(
            broadcast_id, official_document_id=official_document_id, revision_ids=revision_ids)
        parts = self.broadcast_part_reconciliation_details(
            broadcast_id, official_document_id=official_document_id, revision_ids=revision_ids)
        segments = []
        for segment_id, revision_id, text, payload in records:
            segments.append({"segment_id": str(segment_id), "revision_id": str(revision_id),
                             "text": text, "source_speaker_segments": (payload or {}).get("speaker_segments"),
                             "official_reconciliation": whole.get(revision_id),
                             "source_part_reconciliations": parts.get(revision_id, {})})
        return [part for part in expand_source_speaker_segments(segments)
                if (part.get("official_reconciliation") or {}).get("status") == "MATCHED"]

    def list_ended_broadcasts(
        self,
        committee_name: str | None = None,
        *,
        limit: int = 5,
        offset: int = 0,
        collection: str = "regular",
    ) -> list[dict[str, Any]]:
        if collection not in {"regular", "expansion_test"}:
            raise ValueError("invalid report collection")
        registered_ids = meeting_ids()
        scope_filter = (
            "broadcast.source_system = 'assembly.webcast.go.kr' AND broadcast.external_id = ANY(%s)"
            if collection == "expansion_test" else
            "(broadcast.institution <> 'LEGISLATURE' OR broadcast.committee_name = ANY(%s)) "
            "AND NOT (broadcast.source_system = 'assembly.webcast.go.kr' AND broadcast.external_id = ANY(%s))"
        )
        parameters: list[Any] = (
            [registered_ids] if collection == "expansion_test" else
            [[*TARGET_COMMITTEES, *NATIONAL_ASSEMBLY_BODIES], registered_ids]
        )
        committee_filter = ""
        if committee_name:
            committee_filter = (
                " AND broadcast.institution = 'LEGISLATURE'"
                " AND broadcast.committee_name = %s"
            )
            parameters.append(committee_name)
        parameters.append(limit)
        parameters.append(offset)
        rows = self.connection.execute(
            f"""
            WITH recent_broadcasts AS MATERIALIZED (
                SELECT broadcast.*
                FROM live_broadcasts broadcast
                WHERE broadcast.lifecycle_status = 'ENDED'
                  AND ({scope_filter})
                  AND broadcast.source_system NOT IN (
                    'poc07.demo', 'poc07.test', 'poc07.replay.local',
                    'poc07.replay.kakao'
                  )
                  {committee_filter}
                ORDER BY broadcast.detected_at DESC, broadcast.id DESC
                LIMIT %s OFFSET %s
            )
            SELECT broadcast.id, broadcast.external_id, broadcast.institution,
                   broadcast.committee_name,
                   broadcast.title, broadcast.lifecycle_status, broadcast.source_system,
                   broadcast.caption_source_status, broadcast.capture_status,
                   broadcast.active_transcript_source,
                   broadcast.official_caption_state,
                   broadcast.stt_fallback_status,
                   broadcast.detected_at, broadcast.ended_at,
                   broadcast.last_caption_received_at, broadcast.thumbnail_url,
                   broadcast.review_status, broadcast.official_status,
                   broadcast.official_last_checked_at,
                   resume_activity.possible_resume_at,
                   executive_match.official_briefing_id,
                   executive_match.match_method,
                   caption_stats.segment_count, caption_stats.utterance_count,
                   caption_stats.source_speaker_count,
                   (SELECT COUNT(*) FROM transcript_speaker_overrides speaker_override
                    WHERE speaker_override.broadcast_id = broadcast.id)
                       AS named_speaker_count,
                   official_activity.generated_at AS official_integration_updated_at,
                   CASE
                     WHEN official_activity.generated_at IS NOT NULL THEN 100
                     WHEN broadcast.official_status <> 'PUBLISHED' THEN 0
                     WHEN official_pipeline.document_id IS NULL THEN 20
                     WHEN official_pipeline.job_status = 'PROCESSING' THEN 85
                     WHEN official_pipeline.job_status = 'RETRY_WAIT'
                          AND official_pipeline.publication_stage = 'TEMPORARY'
                       THEN LEAST(75, 45 + FLOOR(
                         GREATEST(0, EXTRACT(EPOCH FROM
                           (now() - official_pipeline.retrieved_at)
                         )) / 60
                       )::integer)
                     WHEN official_pipeline.job_status IN ('RETRY_WAIT', 'FAILED') THEN 70
                     ELSE 45
                   END AS official_comparison_progress,
                   GREATEST(
                       COALESCE(broadcast.ended_at, broadcast.detected_at),
                       COALESCE(brief_activity.generated_at, '-infinity'::timestamptz),
                       COALESCE(official_activity.generated_at, '-infinity'::timestamptz)
                   ) AS result_updated_at
            FROM recent_broadcasts broadcast
            LEFT JOIN LATERAL (
                SELECT MAX(
                    (schedule.scheduled_date + schedule.start_time)
                    AT TIME ZONE 'Asia/Seoul'
                ) AS possible_resume_at
                FROM schedule_entries schedule
                WHERE broadcast.institution = 'LEGISLATURE'
                  AND schedule.committee_name = broadcast.committee_name
                  AND schedule.scheduled_date =
                      (broadcast.ended_at AT TIME ZONE 'Asia/Seoul')::date
                  AND schedule.start_time >
                      (broadcast.ended_at AT TIME ZONE 'Asia/Seoul')::time
            ) resume_activity ON true
            LEFT JOIN LATERAL (
                SELECT COUNT(*) AS segment_count,
                       COUNT(*) FILTER (
                           WHERE ordered.speaker_label IS DISTINCT FROM ordered.previous_speaker
                       ) AS utterance_count,
                       COUNT(DISTINCT ordered.speaker_label) AS source_speaker_count
                FROM (
                    SELECT segment.speaker_label,
                           lag(segment.speaker_label) OVER (
                               ORDER BY segment.last_received_at, segment.source_segment_id
                           ) AS previous_speaker
                    FROM transcript_segments segment
                    WHERE segment.broadcast_id = broadcast.id
                ) ordered
            ) caption_stats ON true
            LEFT JOIN LATERAL (
                SELECT brief.generated_at
                FROM meeting_briefs brief
                WHERE brief.broadcast_id = broadcast.id
                ORDER BY (brief.provider = 'mistral') DESC,
                         brief.generated_at DESC, brief.id DESC
                LIMIT 1
            ) brief_activity ON true
            LEFT JOIN LATERAL (
                SELECT integration.generated_at
                FROM meeting_official_integrations integration
                WHERE integration.broadcast_id = broadcast.id
                  AND integration.status = 'READY'
                  AND COALESCE(
                      integration.usage_metadata->>'reuse_reason', ''
                  ) <> 'TEMPORARY_UPDATE_DEFERRED'
                ORDER BY integration.generated_at DESC, integration.id DESC
                LIMIT 1
            ) official_activity ON true
            LEFT JOIN LATERAL (
                SELECT document.id AS document_id,
                       document.publication_stage, document.retrieved_at,
                       job.status AS job_status
                FROM broadcast_official_publications publication
                JOIN official_transcript_documents document
                  ON document.meeting_id = publication.meeting_id
                 AND document.conference_id = publication.conference_id
                LEFT JOIN LATERAL (
                    SELECT status
                    FROM meeting_official_integration_jobs
                    WHERE broadcast_id = broadcast.id
                      AND official_document_id = document.id
                    ORDER BY updated_at DESC, id DESC LIMIT 1
                ) job ON true
                WHERE publication.broadcast_id = broadcast.id
                ORDER BY (document.publication_stage = 'FINAL') DESC,
                         EXISTS (
                             SELECT 1 FROM official_transcript_utterances utterance
                             JOIN official_utterance_annotations annotation
                               ON annotation.utterance_id = utterance.id
                             WHERE utterance.document_id = document.id
                         ) DESC,
                         document.retrieved_at DESC, document.id DESC
                LIMIT 1
            ) official_pipeline ON true
            LEFT JOIN executive_official_matches executive_match
              ON executive_match.broadcast_id = broadcast.id
            ORDER BY broadcast.detected_at DESC, broadcast.id DESC
            """,
            parameters,
        ).fetchall()
        columns = (
            "broadcast_id",
            "external_id",
            "institution",
            "committee_name",
            "title",
            "lifecycle_status",
            "source_system",
            "caption_source_status",
            "capture_status",
            "active_transcript_source",
            "official_caption_state",
            "stt_fallback_status",
            "detected_at",
            "ended_at",
            "last_caption_received_at",
            "thumbnail_url",
            "review_status",
            "official_status",
            "official_last_checked_at",
            "possible_resume_at",
            "official_briefing_id",
            "executive_match_method",
            "segment_count",
            "utterance_count",
            "source_speaker_count",
            "named_speaker_count",
            "official_integration_updated_at",
            "official_comparison_progress",
            "result_updated_at",
        )
        items = [dict(zip(columns, row, strict=True)) for row in rows]
        return items

    def list_ended_broadcasts_for_schedule_range(
        self, start_date: Any, end_date: Any,
    ) -> list[dict[str, Any]]:
        """Return real, ended legislature broadcasts that can evidence a calendar slot."""
        rows = self.connection.execute(
            """
            SELECT broadcast.id, broadcast.meeting_id, broadcast.external_id,
                   broadcast.committee_name, broadcast.title,
                   (broadcast.detected_at AT TIME ZONE 'Asia/Seoul')::date,
                   (broadcast.detected_at AT TIME ZONE 'Asia/Seoul')::time,
                   broadcast.ended_at, broadcast.source_system
            FROM live_broadcasts broadcast
            WHERE broadcast.lifecycle_status = 'ENDED'
              AND broadcast.institution = 'LEGISLATURE'
              AND broadcast.committee_name = ANY(%s)
              AND broadcast.source_system NOT IN (
                'poc07.demo', 'poc07.test', 'poc07.replay.local',
                'poc07.replay.kakao'
              )
              AND (broadcast.detected_at AT TIME ZONE 'Asia/Seoul')::date
                  BETWEEN %s AND %s
            ORDER BY broadcast.detected_at, broadcast.id
            """,
            ([*TARGET_COMMITTEES, *NATIONAL_ASSEMBLY_BODIES], start_date, end_date),
        ).fetchall()
        columns = (
            "broadcast_id", "meeting_id", "external_id", "committee_name",
            "title", "broadcast_date", "broadcast_time", "ended_at",
            "source_system",
        )
        return [dict(zip(columns, row, strict=True)) for row in rows]

    def broadcast_official_context(
        self, broadcast_id: uuid.UUID
    ) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            SELECT broadcast.official_status, broadcast.official_last_checked_at,
                   broadcast.review_status, publication.conference_id,
                   publication.official_url, publication.pdf_url,
                   publication.reconciliation_status, publication.body_contract_status,
                   document.id, document.publication_stage, document.authority_status,
                   document.utterance_count, job.status, job.attempt_count,
                   job.next_attempt_at, job.updated_at,
                   broadcast.final_segment_count,
                   broadcast.matched_segment_count,
                   broadcast.official_context_stats_updated_at
            FROM live_broadcasts broadcast
            LEFT JOIN LATERAL (
                SELECT id, meeting_id, conference_id, official_url, pdf_url,
                       reconciliation_status, body_contract_status
                FROM broadcast_official_publications
                WHERE broadcast_id = broadcast.id
                ORDER BY matched_at DESC, id DESC LIMIT 1
            ) publication ON true
            LEFT JOIN LATERAL (
                SELECT id, publication_stage, authority_status, utterance_count
                FROM official_transcript_documents
                WHERE meeting_id = publication.meeting_id
                  AND conference_id = publication.conference_id
                ORDER BY (publication_stage = 'FINAL') DESC,
                         retrieved_at DESC, id DESC LIMIT 1
            ) document ON true
            LEFT JOIN LATERAL (
                SELECT status, attempt_count, next_attempt_at, updated_at
                FROM meeting_official_integration_jobs
                WHERE broadcast_id = broadcast.id
                  AND official_document_id = document.id
                ORDER BY updated_at DESC, id DESC LIMIT 1
            ) job ON true
            WHERE broadcast.id = %s AND broadcast.institution = 'LEGISLATURE'
              AND broadcast.lifecycle_status = 'ENDED'
            """,
            (broadcast_id,),
        ).fetchone()
        if not row:
            return None
        columns = (
            "official_status",
            "official_last_checked_at",
            "review_status",
            "conference_id",
            "official_url",
            "official_pdf_url",
            "reconciliation_status",
            "body_contract_status",
            "official_document_id",
            "publication_stage",
            "official_authority_status",
            "official_utterance_count",
            "integration_job_status",
            "integration_attempt_count",
            "integration_next_attempt_at",
            "integration_job_updated_at",
            "final_segment_count",
            "matched_segment_count",
            "official_context_stats_updated_at",
        )
        item = dict(zip(columns, row, strict=True))
        item["unmatched_segment_count"] = max(
            0, item["final_segment_count"] - item["matched_segment_count"]
        )
        if item["official_status"] != "PUBLISHED":
            item["processing_stage"] = "OFFICIAL_PUBLICATION_PENDING"
        elif not item["publication_stage"]:
            item["processing_stage"] = "OFFICIAL_BODY_PENDING"
        elif item["integration_job_status"] == "PROCESSING":
            item["processing_stage"] = "COMPARISON_PROCESSING"
        elif item["integration_job_status"] == "RETRY_WAIT":
            item["processing_stage"] = "COMPARISON_RETRY_WAIT"
        elif item["integration_job_status"] == "FAILED":
            item["processing_stage"] = "COMPARISON_FAILED"
        elif item["integration_job_status"] == "READY":
            item["processing_stage"] = "COMPARISON_COMPLETE"
        else:
            item["processing_stage"] = "COMPARISON_QUEUED"
        return item

    def refresh_official_context_stats(
        self, broadcast_ids: Iterable[uuid.UUID]
    ) -> int:
        """Count current final captions matched to the current official document."""
        ids = list(dict.fromkeys(broadcast_ids))
        if not ids:
            return 0
        row = self.connection.execute(
            """
            WITH target AS MATERIALIZED (
                SELECT id FROM live_broadcasts WHERE id = ANY(%s)
            ), current_documents AS MATERIALIZED (
                SELECT target.id AS broadcast_id,
                       document.id AS official_document_id
                FROM target
                LEFT JOIN LATERAL (
                    SELECT meeting_id, conference_id
                    FROM broadcast_official_publications
                    WHERE broadcast_id = target.id
                    ORDER BY matched_at DESC, id DESC LIMIT 1
                ) publication ON true
                LEFT JOIN LATERAL (
                    SELECT id
                    FROM official_transcript_documents
                    WHERE meeting_id = publication.meeting_id
                      AND conference_id = publication.conference_id
                    ORDER BY (publication_stage = 'FINAL') DESC,
                             retrieved_at DESC, id DESC LIMIT 1
                ) document ON true
            ), final_counts AS MATERIALIZED (
                SELECT segment.broadcast_id, COUNT(*)::integer AS count
                FROM transcript_segments segment
                JOIN target ON target.id = segment.broadcast_id
                WHERE segment.is_final
                GROUP BY segment.broadcast_id
            ), matched_counts AS MATERIALIZED (
                SELECT segment.broadcast_id, COUNT(*)::integer AS count
                FROM transcript_segments segment
                JOIN current_documents current_document
                  ON current_document.broadcast_id = segment.broadcast_id
                JOIN LATERAL (
                    SELECT id
                    FROM transcript_segment_revisions
                    WHERE segment_id = segment.id
                    ORDER BY revision_number DESC
                    LIMIT 1
                ) revision ON true
                JOIN LATERAL (
                    SELECT 1
                    FROM transcript_official_reconciliations reconciliation
                    JOIN official_transcript_utterances utterance
                      ON utterance.id = reconciliation.official_utterance_id
                    WHERE reconciliation.transcript_revision_id = revision.id
                      AND reconciliation.reconciliation_status = 'MATCHED'
                      AND utterance.document_id =
                          current_document.official_document_id
                    LIMIT 1
                ) matched ON true
                WHERE segment.is_final
                  AND current_document.official_document_id IS NOT NULL
                GROUP BY segment.broadcast_id
            ), updated AS (
                UPDATE live_broadcasts broadcast
                SET final_segment_count = COALESCE(finals.count, 0),
                    matched_segment_count = COALESCE(matches.count, 0),
                    official_context_stats_updated_at = now()
                FROM target
                LEFT JOIN final_counts finals ON finals.broadcast_id = target.id
                LEFT JOIN matched_counts matches ON matches.broadcast_id = target.id
                WHERE broadcast.id = target.id
                RETURNING broadcast.id
            )
            SELECT COUNT(*) FROM updated
            """,
            (ids,),
        ).fetchone()
        return int(row[0] or 0) if row else 0

    def broadcast_official_material(
        self, broadcast_id: uuid.UUID, *, document_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        document_row = self.connection.execute(
            """
            SELECT document.id, document.conference_id, document.publication_stage,
                   document.authority_status, document.status_text, document.title,
                   document.utterance_count, document.retrieved_at,
                   source_version.retrieved_at AS semantic_first_seen_at,
                   publication.official_url, publication.pdf_url
            FROM broadcast_official_publications publication
            JOIN official_transcript_documents document
              ON document.meeting_id = publication.meeting_id
             AND document.conference_id = publication.conference_id
            JOIN source_document_versions source_version
              ON source_version.id = document.source_document_version_id
            WHERE publication.broadcast_id = %s
              AND (%s::uuid IS NULL OR document.id = %s::uuid)
            ORDER BY (document.publication_stage = 'FINAL') DESC,
                     EXISTS (
                         SELECT 1 FROM official_transcript_utterances utterance
                         JOIN official_utterance_annotations annotation
                           ON annotation.utterance_id = utterance.id
                         WHERE utterance.document_id = document.id
                     ) DESC,
                     document.retrieved_at DESC, document.id DESC
            LIMIT 1
            """,
            (broadcast_id, document_id, document_id),
        ).fetchone()
        if not document_row:
            return {"document": None, "utterances": []}
        document_columns = (
            "document_id",
            "conference_id",
            "publication_stage",
            "authority_status",
            "status_text",
            "title",
            "utterance_count",
            "retrieved_at",
            "semantic_first_seen_at",
            "official_url",
            "official_pdf_url",
        )
        document = dict(zip(document_columns, document_row, strict=True))
        rows = self.connection.execute(
            """
            SELECT utterance.id, utterance.sequence_number,
                   utterance.speaker_name, utterance.speaker_role,
                   utterance.text, utterance.source_locator,
                   COALESCE(annotation.topics, ARRAY[]::text[]),
                   COALESCE(annotation.ministries, ARRAY[]::text[]),
                   COALESCE(annotation.utterance_kind, 'OTHER'),
                   COALESCE(annotation.evidence_keywords, ARRAY[]::text[]),
                   COALESCE(
                       array_agg(DISTINCT agenda.agenda_name)
                           FILTER (WHERE agenda.agenda_name IS NOT NULL),
                       ARRAY[]::text[]
                   ) AS agenda_titles
            FROM official_transcript_utterances utterance
            LEFT JOIN LATERAL (
                SELECT topics, ministries, utterance_kind, evidence_keywords
                FROM official_utterance_annotations
                WHERE utterance_id = utterance.id
                ORDER BY generated_at DESC, id DESC
                LIMIT 1
            ) annotation ON true
            LEFT JOIN official_utterance_agenda_links agenda_link
              ON agenda_link.utterance_id = utterance.id
             AND agenda_link.reconciliation_status = 'MATCHED'
            LEFT JOIN agenda_items agenda ON agenda.id = agenda_link.agenda_item_id
            WHERE utterance.document_id = %s
            GROUP BY utterance.id, utterance.sequence_number,
                     utterance.speaker_name, utterance.speaker_role,
                     utterance.text, utterance.source_locator,
                     annotation.topics, annotation.ministries,
                     annotation.utterance_kind, annotation.evidence_keywords
            ORDER BY utterance.sequence_number
            """,
            (document["document_id"],),
        ).fetchall()
        columns = (
            "utterance_id",
            "sequence_number",
            "speaker_name",
            "speaker_role",
            "text",
            "source_locator",
            "topics",
            "ministries",
            "utterance_kind",
            "evidence_keywords",
            "agenda_titles",
        )
        return {
            "document": document,
            "utterances": [dict(zip(columns, row, strict=True)) for row in rows],
        }

    def official_utterance_page(
        self, document_id: uuid.UUID, *, offset: int, limit: int,
        query: str = "",
    ) -> dict[str, Any]:
        """Read the complete current official speaker record in bounded pages."""
        search = f"%{query.strip()}%" if query.strip() else None
        total = self.connection.execute(
            """
            SELECT COUNT(*)
            FROM official_transcript_utterances
            WHERE document_id = %s
              AND (%s::text IS NULL OR speaker_name ILIKE %s
                   OR text ILIKE %s)
            """,
            (document_id, search, search, search),
        ).fetchone()[0]
        rows = self.connection.execute(
            """
            SELECT id, sequence_number, speaker_name, speaker_role,
                   text, source_locator
            FROM official_transcript_utterances
            WHERE document_id = %s
              AND (%s::text IS NULL OR speaker_name ILIKE %s
                   OR text ILIKE %s)
            ORDER BY sequence_number
            LIMIT %s OFFSET %s
            """,
            (document_id, search, search, search, limit, offset),
        ).fetchall()
        columns = (
            "utterance_id", "sequence_number", "speaker_name", "speaker_role",
            "text", "source_locator",
        )
        return {
            "items": [dict(zip(columns, row, strict=True)) for row in rows],
            "total": int(total), "offset": offset,
            "next_offset": offset + len(rows),
            "has_more": offset + len(rows) < total,
        }

    def list_open_follow_up_tasks(
        self,
        committee_name: str | None = None,
        *,
        ministry: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        parameters: list[Any] = []
        committee_filter = ""
        if committee_name:
            committee_filter = " AND broadcast.committee_name = %s"
            parameters.append(committee_name)
        rows = self.connection.execute(
            f"""
            SELECT DISTINCT ON (segment.id)
                   broadcast.id, broadcast.title, broadcast.committee_name,
                   broadcast.lifecycle_status, broadcast.ended_at,
                   broadcast.source_system, revision.id, revision.text,
                   revision.speaker_label, revision.received_at,
                   revision.source_payload
            FROM transcript_segments segment
            JOIN transcript_segment_revisions revision ON revision.segment_id = segment.id
            JOIN live_broadcasts broadcast ON broadcast.id = segment.broadcast_id
            WHERE broadcast.institution = 'LEGISLATURE'
              AND broadcast.source_system NOT IN (
                'poc07.demo', 'poc07.test', 'poc07.replay.local', 'poc07.replay.kakao'
              )
              AND revision.is_final = true
              AND (broadcast.lifecycle_status = 'LIVE'
                   OR broadcast.ended_at >= now() - interval '30 days')
              {committee_filter}
            ORDER BY segment.id, revision.event_cursor DESC
            """,
            parameters,
        ).fetchall()
        columns = (
            "broadcast_id",
            "broadcast_title",
            "committee_name",
            "lifecycle_status",
            "ended_at",
            "source_system",
            "evidence_revision_id",
            "evidence_text",
            "speaker_label",
            "received_at",
            "source_payload",
        )
        evidence = [dict(zip(columns, row, strict=True)) for row in rows]
        evidence.sort(key=lambda item: item["received_at"])
        tasks: dict[tuple[Any, str], dict[str, Any]] = {}
        resolved_topics: set[tuple[Any, str]] = set()
        for item in evidence:
            payload = item.pop("source_payload", {})
            insight = payload.get("insight") if isinstance(payload, dict) else None
            if not isinstance(insight, dict):
                continue
            topic_id = str(insight.get("topic_id") or "other-live-topic")
            topic_key = (item["broadcast_id"], topic_id)
            if (
                insight.get("resolution") is True
                or insight.get("task_status") == "RESOLVED"
            ):
                resolved_topics.add(topic_key)
                for key in [
                    key
                    for key in tasks
                    if key[0] == item["broadcast_id"]
                    and tasks[key]["topic_id"] == topic_id
                ]:
                    tasks.pop(key, None)
                continue
            task_text = insight.get("task")
            if not isinstance(task_text, str) or insight.get("task_status") != "OPEN":
                continue
            resolved_topics.discard(topic_key)
            ministries = [
                value
                for value in insight.get("ministries", [])
                if isinstance(value, str) and value.strip()
            ]
            if ministry and ministry not in ministries:
                continue
            task_id = str(insight.get("task_id") or item["evidence_revision_id"])
            tasks[(item["broadcast_id"], task_id)] = {
                **item,
                "task_id": task_id,
                "task": task_text,
                "topic_id": topic_id,
                "topic": str(insight.get("topic") or "기타 현안"),
                "ministries": ministries,
                "authority_status": "PROVISIONAL",
            }
        result = sorted(
            tasks.values(), key=lambda item: item["received_at"], reverse=True
        )
        return result[:limit]

    def _transcript_snapshot(
        self,
        committee_name: str | None,
        *,
        lifecycle_status: str,
        broadcast_id: uuid.UUID | None = None,
        include_test: bool = False,
        broadcasts_only: bool = False,
    ) -> dict[str, Any]:
        if lifecycle_status not in {"LIVE", "ENDED"}:
            raise ValueError("unsupported lifecycle status")
        parameters: list[Any] = [lifecycle_status]
        committee_filter = ""
        if committee_name:
            committee_filter = " AND committee_name = %s"
            parameters.append(committee_name)
        broadcast_filter = ""
        if broadcast_id:
            broadcast_filter = " AND id = %s"
            parameters.append(broadcast_id)
        order_and_limit = (
            "ORDER BY detected_at, external_id"
            if lifecycle_status == "LIVE"
            else "ORDER BY ended_at DESC NULLS LAST, detected_at DESC LIMIT 1"
        )
        test_filter = "" if include_test else """AND source_system NOT IN (
          'poc07.test', 'poc07.replay.local', 'poc07.replay.kakao'
        )"""
        broadcasts = self.connection.execute(
            f"""
            SELECT id, external_id, committee_name, title, lifecycle_status,
                   source_system, capture_status, active_transcript_source,
                   official_caption_state, stt_fallback_status,
                   detected_at, last_seen_at,
                   last_caption_received_at, thumbnail_url, ended_at
            FROM live_broadcasts
            WHERE lifecycle_status = %s
              AND source_system <> 'poc07.demo'
              {test_filter}
            {committee_filter}
            {broadcast_filter}
            {order_and_limit}
            """,
            parameters,
        ).fetchall()
        columns = (
            "broadcast_id",
            "external_id",
            "committee_name",
            "title",
            "lifecycle_status",
            "source_system",
            "capture_status",
            "active_transcript_source",
            "official_caption_state",
            "stt_fallback_status",
            "detected_at",
            "last_seen_at",
            "last_caption_received_at",
            "thumbnail_url",
            "ended_at",
        )
        broadcast_items = [dict(zip(columns, row, strict=True)) for row in broadcasts]
        if broadcasts_only:
            return {"broadcasts": broadcast_items}
        broadcast_ids = [item["broadcast_id"] for item in broadcast_items]
        if not broadcast_ids:
            return {"broadcasts": [], "segments": [], "cursor": 0}

        # A revision and its broadcast cursor are committed in the same transaction.
        cursor = self.connection.execute(
            "SELECT COALESCE(MAX(source_last_event_cursor), 0) FROM live_broadcasts WHERE id = ANY(%s)",
            (broadcast_ids,),
        ).fetchone()[0]
        # Only the selected version's text and metadata enter the outer result.
        rows = self.connection.execute(
            f"""
            SELECT segment.id, revision.id, segment.broadcast_id, segment.source_segment_id,
                   revision.event_cursor, revision.text, revision.speaker_label,
                   revision.is_final, revision.received_at, revision.content_hash,
                   revision.source_payload
            FROM transcript_segments segment
            JOIN live_broadcasts b ON b.id=segment.broadcast_id
            JOIN LATERAL (
                SELECT r.* FROM transcript_segment_revisions r
                WHERE r.segment_id=segment.id AND r.event_cursor <= %s
                ORDER BY r.event_cursor DESC LIMIT 1
            ) revision ON true
            WHERE segment.broadcast_id = ANY(%s)
              AND {transcript_source('b', 'segment')}
            ORDER BY segment.id
            """,
            (cursor, broadcast_ids),
        ).fetchall()
        segment_columns = (
            "segment_id",
            "revision_id",
            "broadcast_id",
            "source_segment_id",
            "cursor",
            "text",
            "speaker_label",
            "is_final",
            "received_at",
            "content_hash",
            "source_payload",
        )
        segments = [dict(zip(segment_columns, row, strict=True)) for row in rows]
        for item in segments:
            source_payload = item.pop("source_payload", {})
            speaker_segments = (
                source_payload.get("speaker_segments")
                if isinstance(source_payload, dict)
                else None
            )
            item["source_speaker_segments"] = (
                speaker_segments if isinstance(speaker_segments, list) else []
            )
            hint = (
                source_payload.get("insight")
                if isinstance(source_payload, dict)
                else None
            )
            item["insight_hint"] = hint if isinstance(hint, dict) else None
        segments.sort(key=lambda item: (item["received_at"], item["cursor"]))
        return {"broadcasts": broadcast_items, "segments": segments, "cursor": cursor}

    def transcript_events_after(
        self,
        cursor: int,
        *,
        committee_name: str | None = None,
        broadcast_id: uuid.UUID | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        parameters: list[Any] = [cursor]
        committee_filter = ""
        if committee_name:
            committee_filter = " AND broadcast.committee_name = %s"
            parameters.append(committee_name)
        broadcast_filter = ""
        if broadcast_id:
            broadcast_filter = " AND broadcast.id = %s"
            parameters.append(broadcast_id)
        parameters.append(limit)
        rows = self.connection.execute(
            f"""
            SELECT revision.event_cursor, segment.id, segment.broadcast_id,
                   broadcast.external_id, broadcast.committee_name, broadcast.title,
                   segment.source_segment_id, revision.text, revision.speaker_label,
                   revision.is_final, revision.received_at, revision.content_hash,
                   broadcast.lifecycle_status, revision.source_payload
            FROM transcript_segment_revisions revision
            JOIN transcript_segments segment ON segment.id = revision.segment_id
            JOIN live_broadcasts broadcast ON broadcast.id = segment.broadcast_id
            WHERE revision.event_cursor > %s
              AND {transcript_source('broadcast', 'segment')}
              AND broadcast.lifecycle_status = 'LIVE'
              AND broadcast.source_system NOT IN (
                'poc07.demo', 'poc07.test', 'poc07.replay.local', 'poc07.replay.kakao'
              )
              {committee_filter} {broadcast_filter}
            ORDER BY revision.event_cursor
            LIMIT %s
            """,
            parameters,
        ).fetchall()
        columns = (
            "cursor",
            "segment_id",
            "broadcast_id",
            "external_id",
            "committee_name",
            "title",
            "source_segment_id",
            "text",
            "speaker_label",
            "is_final",
            "received_at",
            "content_hash",
            "lifecycle_status",
            "source_payload",
        )
        items = [dict(zip(columns, row, strict=True)) for row in rows]
        for item in items:
            source_payload = item.pop("source_payload", {})
            speaker_segments = (
                source_payload.get("speaker_segments")
                if isinstance(source_payload, dict)
                else None
            )
            item["source_speaker_segments"] = (
                speaker_segments if isinstance(speaker_segments, list) else []
            )
            hint = (
                source_payload.get("insight")
                if isinstance(source_payload, dict)
                else None
            )
            item["insight_hint"] = hint if isinstance(hint, dict) else None
        return items

    def _upsert_document(
        self,
        source: SourceVersionInput,
        source_system: str | None = None,
    ) -> uuid.UUID:
        external_id = hashlib.sha256(source.source_url.encode("utf-8")).hexdigest()
        row = self.connection.execute(
            """
            INSERT INTO source_documents (
                id, source_system, source_type, external_id, canonical_url, first_seen_at
            ) VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (source_system, source_type, external_id)
            DO UPDATE SET canonical_url = EXCLUDED.canonical_url RETURNING id
            """,
            (
                uuid.uuid4(),
                source_system or self.source_system,
                source.source_type,
                external_id,
                source.source_url,
                source.retrieved_at,
            ),
        ).fetchone()
        return row[0]

    def _upsert_source_version(
        self,
        document_id: uuid.UUID,
        source: SourceVersionInput,
        *,
        authority_status: str = "OFFICIAL",
    ) -> uuid.UUID:
        from psycopg.types.json import Jsonb

        row = self.connection.execute(
            """
            INSERT INTO source_document_versions (
                id, source_document_id, content_hash, source_url, raw_path,
                retrieved_at, parser_version, content_type, authority_status, metadata
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (source_document_id, content_hash)
            DO UPDATE SET parser_version = EXCLUDED.parser_version RETURNING id
            """,
            (
                uuid.uuid4(),
                document_id,
                source.content_hash,
                source.source_url,
                str(source.raw_path),
                source.retrieved_at,
                source.parser_version,
                source.content_type,
                authority_status,
                Jsonb(source.metadata),
            ),
        ).fetchone()
        return row[0]
