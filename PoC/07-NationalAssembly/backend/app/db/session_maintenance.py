"""Lifecycle and local briefings for requests outside the live model window."""
from __future__ import annotations

from typing import Any

from .watch_repository import watch_key_sentence
from .watch_summary_repository import WatchSummaryRepository
from ..services.watch_summary import PROMPT_VERSION


def archive_claims(rows: list[tuple]) -> list[dict[str, Any]]:
    # Prefer already summarised turns, and retain a direct citation for every claim.
    groups: dict[tuple[str, str], list[str]] = {}
    for match_id, speaker, excerpt, term, title, summary in rows:
        if summary and 12 <= len(summary.strip()) <= 360:
            heading, text = title or "주요 논의", summary.strip()
        else:
            heading = f"{speaker or '화자 미확인'} 발언 발췌"
            text = watch_key_sentence(excerpt, term)
        if text:
            groups.setdefault((heading[:60], text), []).append(str(match_id))
    # Pick distinct discussion topics before adding more examples from the same topic.
    ordered = sorted(groups, key=lambda k: (k[0].endswith("발언 발췌"), -len(groups[k])))
    chosen: list[tuple[str, str]] = []
    for k in ordered:
        if not any(k[0] == line[0] for line in chosen):
            chosen.append(k)
        if len(chosen) == 4:
            break
    chosen += [k for k in ordered if k not in chosen][:4-len(chosen)]
    return [{"title": title, "text": text, "evidence_ids": groups[(title, text)]}
            for title, text in chosen]


def finish_archived_request(db: Any, session: Any) -> bool:
    repo = WatchSummaryRepository(db)
    evidence = repo.evidence(session)
    if not evidence:
        return False
    if db.execute("""SELECT 1 FROM watch_summary_versions WHERE session_id=%s AND status='READY'
                     AND evidence_set_hash=%s AND prompt_version=%s""",
                  (session, repo.evidence_hash(evidence), PROMPT_VERSION)).fetchone():
        repo.clear_request(session)
        return True
    rows = db.execute("""
        WITH points AS (
            SELECT split_part(seg, ':', 1) AS segment, topic->>'title' AS title,
                   point->>'summary' AS brief, d.sequence
            FROM watch_dispatches d
            CROSS JOIN LATERAL jsonb_array_elements(d.details->'topics') topic
            CROSS JOIN LATERAL jsonb_array_elements(topic->'points') point
            CROSS JOIN LATERAL jsonb_array_elements_text(point->'segment_ids') seg
            WHERE d.session_id=%s AND d.stage=2
        )
        SELECT m.id,m.speaker_label,m.excerpt,m.matched_term,p.title,p.brief
        FROM watch_matches m LEFT JOIN (
            SELECT DISTINCT ON (segment) * FROM points WHERE brief IS NOT NULL
            ORDER BY segment,sequence DESC,brief
        ) p ON p.segment=m.segment_id::text
        WHERE m.session_id=%s ORDER BY m.matched_at,m.id""", (session, session)).fetchall()
    claims = archive_claims(rows)
    if not claims:
        return False
    version = repo.claim(session, evidence, provider="저장 자료", model="local-citations",
                         prompt_version=PROMPT_VERSION)
    if version is None:
        return False
    topics = list(dict.fromkeys(c["title"] for c in claims if not c["title"].endswith("발언 발췌")))
    overview = " · ".join(topics) if topics else f"관련 발언 {len(evidence)}건에서 주요 문장을 발췌했습니다."
    repo.complete(version, summary=overview, claims=claims, input_tokens=0, output_tokens=0, cost_usd=0)
    repo.clear_request(session)
    return True


def maintain_sessions(db: Any) -> tuple[int, int]:
    # The parent broadcast is authoritative, including a corrected resumption.
    updated = db.execute("""
        UPDATE watch_sessions s SET status=b.lifecycle_status, updated_at=now()
        FROM live_broadcasts b WHERE s.broadcast_id=b.id
          AND b.source_system IN ('assembly.webcast.go.kr','ktv.go.kr')
          AND s.status<>b.lifecycle_status
          AND (b.lifecycle_status='LIVE' OR (
                b.lifecycle_status='ENDED' AND b.ended_at<=now()-interval '5 minutes'
                AND NOT EXISTS (SELECT 1 FROM watch_broadcast_signals g
                                WHERE g.broadcast_id=b.id AND g.state='RECESS')
                AND NOT EXISTS (SELECT 1 FROM watch_topic_episodes e
                                WHERE e.session_id=s.id AND e.status IN ('OPEN','WAITING'))))
        """).rowcount
    requests = db.execute("""
        SELECT s.id FROM watch_sessions s JOIN live_broadcasts b ON b.id=s.broadcast_id
        WHERE s.status='ENDED' AND b.lifecycle_status='ENDED'
          AND b.source_system IN ('assembly.webcast.go.kr','ktv.go.kr')
          AND s.report_summary_requested_at IS NOT NULL AND s.last_matched_at < now()-interval '24 hours'
          AND NOT EXISTS (SELECT 1 FROM watch_summary_versions v WHERE v.session_id=s.id AND v.status='PENDING')
        ORDER BY s.report_summary_requested_at LIMIT 8 FOR UPDATE OF s SKIP LOCKED
        """).fetchall()
    return updated, sum(finish_archived_request(db, row[0]) for row in requests)
