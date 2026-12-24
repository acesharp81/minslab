"""Bounded, revision-keyed public projections for closed Assembly meetings."""
from __future__ import annotations

import logging
from threading import Event
from collections.abc import Callable
from uuid import UUID
import zlib

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from ..db.connection import connect
from .public_response_cache import PublicResponseCache
from .report_presentation import report_screen_record
from .topic_structure import STRUCTURE_VERSION

log = logging.getLogger(__name__)
# Row versions are ephemeral cache keys, never identifiers in persistent data.
# Select only metadata. In particular, do not detoast briefs or source snapshots.
VERSION = """
SELECT b.xmin::text, p.xmin::text, (now() AT TIME ZONE 'UTC')::date,
 (SELECT array_agg(x.id::text || x.status || x.created_at::text ORDER BY x.id) FROM meeting_topic_structure_batches x
  JOIN meeting_topic_structures t ON x.structure_id=t.id
  JOIN meeting_briefs m ON m.id=t.meeting_brief_id WHERE m.broadcast_id=b.id),
 (SELECT array_agg(f.xmin::text ORDER BY m.id) FROM meeting_brief_finalization_state f
  JOIN meeting_briefs m ON m.id=f.meeting_brief_id WHERE m.broadcast_id=b.id),
 (SELECT array_agg(m.xmin::text ORDER BY m.id) FROM meeting_briefs m WHERE m.broadcast_id=b.id),
 (SELECT array_agg(s.xmin::text ORDER BY s.id) FROM meeting_topic_structures s
  JOIN meeting_briefs m ON m.id=s.meeting_brief_id WHERE m.broadcast_id=b.id),
 (SELECT array_agg(o.xmin::text ORDER BY o.id) FROM transcript_speaker_overrides o WHERE o.broadcast_id=b.id),
 (SELECT array_agg(a.xmin::text ORDER BY a.id) FROM broadcast_official_publications a WHERE a.broadcast_id=b.id),
 (SELECT array_agg(d.xmin::text ORDER BY d.id) FROM official_transcript_documents d
  JOIN broadcast_official_publications a ON a.meeting_id=d.meeting_id AND a.conference_id=d.conference_id
  WHERE a.broadcast_id=b.id),
 (SELECT array_agg(j.xmin::text ORDER BY j.id) FROM meeting_official_integration_jobs j WHERE j.broadcast_id=b.id),
 (SELECT array_agg(i.xmin::text ORDER BY i.id) FROM meeting_official_integrations i WHERE i.broadcast_id=b.id),
 (SELECT array_agg(c.xmin::text ORDER BY c.id) FROM meeting_official_change_reports c
  JOIN meeting_official_integrations i ON i.id=c.integration_id WHERE i.broadcast_id=b.id)
FROM live_broadcasts b JOIN meeting_brief_progress p ON p.broadcast_id=b.id
WHERE b.id=%s AND b.institution='LEGISLATURE' AND b.lifecycle_status='ENDED'
 AND p.status='COMPLETED'
 AND EXISTS (
    SELECT 1 FROM meeting_topic_structures t
    WHERE t.version=%s AND t.status='READY' AND t.meeting_brief_id=(
        -- Follow MeetingBriefRepository.latest. Historical attempts may stay PROCESSING.
        SELECT m.id FROM meeting_briefs m WHERE m.broadcast_id=b.id
        ORDER BY (m.provider IN ('mistral','nvidia','openrouter','openai','gemini','groq')) DESC,
                 m.generated_at DESC, m.id DESC LIMIT 1
    )
 )
"""
RECENT = """
SELECT b.id FROM live_broadcasts b JOIN meeting_brief_progress p ON p.broadcast_id=b.id
WHERE b.institution='LEGISLATURE' AND b.lifecycle_status='ENDED' AND p.status='COMPLETED'
 AND b.final_segment_count>=1000
ORDER BY b.detected_at DESC LIMIT 6
"""


def revision(database: str, broadcast: UUID) -> str | None:
    with connect(database) as db:
        row = db.execute(VERSION, (broadcast, STRUCTURE_VERSION)).fetchone()
    return repr(row) if row else None


def pack(record: dict) -> bytes:
    def encode(value: dict) -> bytes:
        return zlib.compress(JSONResponse(jsonable_encoder(value)).body, 1)
    screen = encode(report_screen_record(record))
    return len(screen).to_bytes(4, "big") + screen + encode(record)


class BriefProjections:
    def __init__(self) -> None:
        self.cache = PublicResponseCache(max_entries=16, max_bytes=64*1024*1024)

    def get(self, database: str, broadcast: UUID, build: Callable[[UUID], dict], *,
            screen: bool | None) -> bytes | None:
        if not database:
            return None
        try:
            key = revision(database, broadcast)
        except Exception as exc:
            log.warning("brief.version.unavailable %s", type(exc).__name__)
            return None
        if key is None:
            return None
        data = self.cache.get((broadcast, key), lambda: pack(build(broadcast)), ttl=1800)
        if screen is None:  # Warming must not deserialize a cached response.
            return None
        offset = 4 + int.from_bytes(data[:4], "big")
        return zlib.decompress(data[4:offset] if screen else data[offset:])

    def run(self, stop: Event, database: str, build: Callable[[UUID], dict]) -> None:
        if stop.wait(5):
            return
        while not stop.is_set():
            try:
                with connect(database) as db:
                    recent = db.execute(RECENT).fetchall()
                for (broadcast,) in recent:
                    with connect(database) as db:
                        if db.execute("SELECT 1 FROM live_broadcasts WHERE lifecycle_status='LIVE' LIMIT 1").fetchone():
                            break
                    try:
                        self.get(database, broadcast, build, screen=None)
                    except Exception as exc:
                        log.warning("brief.prepare.failed %s", type(exc).__name__)
                    if stop.wait(4):
                        return
            except Exception as exc:
                log.warning("brief.prepare.unavailable %s", type(exc).__name__)
            stop.wait(90)
