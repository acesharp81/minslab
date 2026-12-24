"""Evidence-only fallback for broadcasts with no exact date/order publication."""
from __future__ import annotations

from bisect import bisect_left
from typing import Any
from uuid import UUID

from ..adapters.official_minutes_body import normalized_match_text as normalize

CONTINUATION = "MIDNIGHT_SAME_SITTING_VERIFIED"
EXCERPT = "AUDIT_EXCERPT_EXACT"


def anchors(live: list[tuple], official: list[tuple]) -> list[tuple]:
    """Unique long, normalized caption substrings in chronological order."""
    texts = [normalize(text) for _, text in official]
    prefixes: dict[str, int] = {}
    for i, text in enumerate(texts):
        for j in range(len(text)-23):
            key = text[j:j+24]
            if prefixes.setdefault(key, i) != i:
                prefixes[key] = -1
    found = []
    seen = set()
    for pos, (revision, raw) in enumerate(live):
        text = normalize(raw)
        index = prefixes.get(text[:24], -1)
        if index < 0 or text in seen or text not in texts[index]:
            continue
        seen.add(text)
        found.append((revision, official[index][0], pos, index))
    return found


def supported(pairs: list[tuple], *, continuation: bool) -> bool:
    ordered: list[int] = []
    for _, _, _, index in pairs:
        pos = bisect_left(ordered, index)
        if pos == len(ordered):
            ordered.append(index)
        else:
            ordered[pos] = index
    return len(ordered) >= (5 if continuation else 3)


def source_rows(db: Any, broadcast: UUID, document: UUID) -> list[tuple]:
    live = db.execute("""
        SELECT r.id,r.text FROM transcript_segments t JOIN LATERAL (
            SELECT id,text FROM transcript_segment_revisions WHERE segment_id=t.id
            ORDER BY revision_number DESC LIMIT 1
        ) r ON true
        WHERE t.broadcast_id=%s AND t.is_final
        ORDER BY t.first_received_at,t.id""", (broadcast,)).fetchall()
    official = db.execute("""SELECT id,text FROM official_transcript_utterances
                              WHERE document_id=%s ORDER BY sequence_number,id""", (document,)).fetchall()
    return anchors(live, official)


def candidate(db: Any, broadcast: UUID, *, plenary: bool) -> list[tuple]:
    if plenary:
        # Same sitting and adjacent end/start around *Seoul* midnight, separate IDs.
        test = """
          JOIN live_broadcasts prev ON prev.title=b.title AND prev.committee_name=b.committee_name
           AND prev.source_system=b.source_system AND prev.id<>b.id AND prev.external_id<>b.external_id
           AND prev.lifecycle_status='ENDED' AND prev.official_status='PUBLISHED'
           AND (prev.detected_at AT TIME ZONE 'Asia/Seoul')::date=(b.detected_at AT TIME ZONE 'Asia/Seoul')::date-1
           AND abs(extract(epoch FROM b.detected_at-prev.ended_at))<=120
          JOIN broadcast_official_publications pub ON pub.broadcast_id=prev.id
          WHERE b.committee_name='본회의' AND b.title ~ '제[0-9]+회.*제[0-9]+차'
            AND (b.detected_at AT TIME ZONE 'Asia/Seoul')::time < time '00:05'
        """
        query = """SELECT DISTINCT ON (pub.conference_id) pub.meeting_id,pub.conference_id,
                 pub.source_document_version_id,pub.official_url,pub.pdf_url
                 FROM live_broadcasts b """ + test + """
                 AND b.id=%s AND b.lifecycle_status='ENDED' AND b.source_system='assembly.webcast.go.kr'
                 ORDER BY pub.conference_id,pub.matched_at DESC,pub.id DESC"""
    else:
        query = """
            SELECT DISTINCT ON (m.conference_id) m.meeting_id,m.conference_id,
                   m.source_document_version_id,m.minutes_url,m.pdf_url
            FROM live_broadcasts b JOIN meeting_versions v ON v.committee_name=b.committee_name
                 AND v.scheduled_date=(b.detected_at AT TIME ZONE 'Asia/Seoul')::date
            JOIN committee_minute_entries m ON m.meeting_id=v.meeting_id
            WHERE b.id=%s AND b.lifecycle_status='ENDED' AND b.source_system='assembly.webcast.go.kr'
              AND b.title LIKE '%%국정감사%%' AND m.conference_id IS NOT NULL
            ORDER BY m.conference_id,m.created_at DESC,m.id DESC"""
    return db.execute(query, (broadcast,)).fetchall()


def supplement(db: Any, broadcast: UUID, committee: str, title: str) -> tuple[list, int]:
    """Return only *whole sitting* candidates. An audit excerpt never publishes a meeting."""
    plenary = committee == "본회의"
    if not plenary and "국정감사" not in (title or ""):
        return [], 0
    candidates = candidate(db, broadcast, plenary=plenary)
    if len(candidates) != 1:
        return [], 0
    record = candidates[0]
    doc = db.execute("""
        SELECT id FROM official_transcript_documents
        WHERE meeting_id=%s AND conference_id=%s AND extraction_status='EXTRACTED'
        ORDER BY (publication_stage='FINAL') DESC,retrieved_at DESC,id DESC LIMIT 1
        """, record[:2]).fetchone()
    if not doc:
        return [], 0
    pairs = source_rows(db, broadcast, doc[0])
    if not supported(pairs, continuation=plenary):
        return [], 0
    if plenary:
        return candidates, 0
    rows = db.execute("""
        INSERT INTO transcript_official_reconciliations
          (id,transcript_revision_id,official_utterance_id,reconciliation_status,match_method,match_confidence)
        SELECT gen_random_uuid(),r,u,'MATCHED',%s,1.0
        FROM unnest(%s::uuid[],%s::uuid[]) AS pairs(r,u)
        ON CONFLICT (transcript_revision_id,official_utterance_id,match_method) DO NOTHING
        """, (EXCERPT, [p[0] for p in pairs], [p[1] for p in pairs]))
    return [], rows.rowcount


def continuation_rows(db: Any, broadcast: UUID, document: UUID, rows: list[dict]) -> list[dict]:
    # Do not import agenda items from the first broadcast into the second report.
    if not db.execute("""SELECT 1 FROM broadcast_official_publications p
                         JOIN official_transcript_documents d ON d.meeting_id=p.meeting_id
                           AND d.conference_id=p.conference_id
                         WHERE p.broadcast_id=%s AND p.match_method=%s AND d.id=%s""",
                      (broadcast, CONTINUATION, document)).fetchone():
        return rows
    pairs = source_rows(db, broadcast, document)
    if not supported(pairs, continuation=True):
        raise ValueError("continuation no longer verified")
    ids = {str(p[1]) for p in pairs}
    indices = [i for i,r in enumerate(rows) if str(r["utterance_id"]) in ids]
    if len(indices) < 5:
        raise ValueError("continuation material incomplete")
    return rows[min(indices):max(indices)+1]


def excerpt_items(db: Any, broadcast: UUID, items: list[dict]) -> list[dict]:
    """Only exact revision-linked evidence in the newest available publication."""
    ids = set()
    for item in items:
        for value in item.get("revision_ids") or []:
            try:
                ids.add(UUID(str(value).split(":")[0]))
            except ValueError:
                continue
    if not ids:
        return []
    rows = db.execute("""
        SELECT DISTINCT u.sequence_number,u.id,u.speaker_name,u.text,d.publication_stage,
               d.authority_status,d.conference_id,u.source_locator,d.id
        FROM transcript_official_reconciliations r
        JOIN transcript_segment_revisions v ON v.id=r.transcript_revision_id
        JOIN transcript_segments s ON s.id=v.segment_id AND s.broadcast_id=%s
        JOIN official_transcript_utterances u ON u.id=r.official_utterance_id
        JOIN official_transcript_documents d ON d.id=u.document_id
        WHERE r.transcript_revision_id=ANY(%s) AND r.match_method=%s AND r.reconciliation_status='MATCHED'
          AND d.id=(SELECT latest.id FROM official_transcript_documents latest
                    WHERE latest.conference_id=d.conference_id AND latest.meeting_id=d.meeting_id
                      AND latest.extraction_status='EXTRACTED'
                    ORDER BY (latest.publication_stage='FINAL') DESC,latest.retrieved_at DESC,latest.id DESC LIMIT 1)
        ORDER BY u.sequence_number,u.id""", (broadcast, list(ids), EXCERPT)).fetchall()
    return [dict(utterance_id=str(uid), sequence_number=seq, speaker_label=who or "공식 발언자",
                 text=text, publication_stage=stage, authority_status=authority,
                 conference_id=cid, source_locator=loc, official_document_id=str(doc),
                 comparison_status="PARTIAL_BASELINE", change_count=0, diff_spans=[],
                 match_method=EXCERPT) for seq,uid,who,text,stage,authority,cid,loc,doc in rows]
