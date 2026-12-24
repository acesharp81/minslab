from __future__ import annotations

import uuid
from datetime import datetime, timezone
from .read_projection_cache import projection_cache
from typing import Any

from psycopg.types.json import Jsonb

from ..services.topic_structure import STRUCTURE_VERSION, source_hash, materialize, validate_response, apply_consolidation
from ..services.topic_structure import (CONSOLIDATION_BATCH, CONSOLIDATION_PROFILE, digest,
                                       WINDOW_PROFILE, SourceWindowMismatch, narrow_legacy_windows)


class TopicStructureRepository:
    def __init__(self, connection: Any):
        self.connection = connection

    def ready_current(self, item: dict[str, Any]) -> dict[str, Any] | None:
        result = self.current(item)
        return result if result and result['topic_structure'].get('consolidation_status') == 'COMPLETED' else None

    def _projection_key(self, item: dict[str, Any]):
        # Only small version metadata crosses the DB connection on a cache hit.
        row = self.connection.execute(
            "SELECT s.id,s.updated_at,count(b.id),max(b.created_at) "
            "FROM meeting_topic_structures s LEFT JOIN meeting_topic_structure_batches b ON b.structure_id=s.id "
            "WHERE s.meeting_brief_id=%s AND s.source_hash=%s AND s.version=%s "
            "GROUP BY s.id", (item['brief_id'],source_hash(item['brief']),STRUCTURE_VERSION),
        ).fetchone()
        if not row:
            return None
        info=getattr(self.connection,'info',None)
        namespace=tuple(str(getattr(info,k,'')) for k in ('host','port','dbname','user'))
        # The full brief hash also invalidates display/finalization metadata;
        # UTC day keeps daily review state current without retaining stale dates.
        return (namespace,tuple(row),digest(item['brief']),datetime.now(timezone.utc).date())

    def progress(self, item: dict[str, Any]) -> dict[str, Any]:
        version=self._projection_key(item)
        key=('progress',version)
        saved=projection_cache.get(key) if version else None
        if saved is not None:
            return saved
        result=self._build_progress(item)
        # Pending/retry decisions depend on the clock and must always be fresh.
        if version and result['status']=='COMPLETED':
            projection_cache.put(key,result)
        return result

    def _build_progress(self, item: dict[str, Any]) -> dict[str, Any]:
        row = self.connection.execute(
            "SELECT CASE WHEN s.result->>'blocked_profile'=%s THEN 'STORAGE_BLOCKED' "
            "WHEN s.status='FAILED' AND s.result ? 'blocked_profile' THEN 'PROCESSING' ELSE s.status END, "
            "count(b.id) FILTER (WHERE b.batch_index<100000 AND b.status='READY'), "
            "count(b.id) FILTER (WHERE b.batch_index=%s AND b.status='READY'), "
            "count(b.id) FILTER (WHERE b.batch_index=%s AND b.status='FAILED' AND b.request_snapshot->>'request_profile'=%s) "
            "FROM meeting_topic_structures s LEFT JOIN meeting_topic_structure_batches b ON b.structure_id=s.id "
            "WHERE s.meeting_brief_id=%s AND s.source_hash=%s AND s.version=%s GROUP BY s.id",
            (WINDOW_PROFILE, CONSOLIDATION_BATCH, CONSOLIDATION_BATCH, CONSOLIDATION_PROFILE, item['brief_id'], source_hash(item['brief']), STRUCTURE_VERSION),
        ).fetchone()
        if not row:
            return {'status': 'PENDING', 'completed_batches': 0}
        state, batches, final, failed = row
        if state == 'STORAGE_BLOCKED':
            return {'status': state, 'completed_batches': batches}
        if state == 'READY':
            structure = self.connection.execute(
                'SELECT id FROM meeting_topic_structures WHERE meeting_brief_id=%s AND source_hash=%s AND version=%s',
                (item['brief_id'], source_hash(item['brief']), STRUCTURE_VERSION),
            ).fetchone()
            from ..services.structure_retry import failed_batch_status
            history = self.batches(structure[0]) if structure else []
            retry_status = failed_batch_status(history)
            if retry_status:
                return {'status': retry_status, 'completed_batches': batches,
                        'consolidation_attempts': failed + final}
            # A repaired source batch invalidates consolidation over the old subset.
            from ..services.topic_structure import consolidation_input
            facets = [f for h in history if h['index'] < 100000 and h['status'] == 'READY'
                      for f in validate_response(h['response'], h['request']['atoms'])]
            issues = consolidation_input(facets)
            matching = [h for h in history if h['index'] == CONSOLIDATION_BATCH
                        and h['request'].get('issues') == issues
                        and h['request'].get('request_profile') == CONSOLIDATION_PROFILE]
            final = 0
            for h in history:
                if h['index'] != CONSOLIDATION_BATCH or h['status'] != 'READY':
                    continue
                try:
                    apply_consolidation(facets, h['response'])
                except ValueError:
                    continue
                final += 1
            failed = sum(h['status'] == 'FAILED' for h in matching)
            if not final:
                from ..services.topic_structure import preserve_unmergeable_issues
                for h in matching:
                    if h.get('error') not in {'INVALID_CONSOLIDATION_ID', 'CYCLIC_CONSOLIDATION'}:
                        continue
                    try:
                        apply_consolidation(facets, preserve_unmergeable_issues(facets, h['response']))
                    except ValueError:
                        continue
                    return {'status': 'PROCESSING', 'completed_batches': batches, 'consolidation_attempts': failed}
        return {'status': 'COMPLETED' if final else 'REVIEW_REQUIRED' if state == 'FAILED' or failed >= 3 else 'PROCESSING',
                'completed_batches': batches, 'consolidation_attempts': failed + final}

    def current(self, item: dict[str, Any]) -> dict[str, Any] | None:
        version=self._projection_key(item)
        if version is None:
            return None
        key=('current',version)
        saved=projection_cache.get(key)
        if saved is not None:
            return saved
        result=self._build_current(item)
        if result is not None:
            projection_cache.put(key,result)
        return result

    def _build_current(self, item: dict[str, Any]) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT id,source_snapshot FROM meeting_topic_structures WHERE meeting_brief_id=%s "
            "AND source_hash=%s AND version=%s AND status='READY'",
            (item['brief_id'], source_hash(item['brief']), STRUCTURE_VERSION),
        ).fetchone()
        if not row:
            return None
        structure_id, snapshot = row
        # Read projection upgrade does not overwrite the original analysis or model responses.
        facets = []
        responses = self.connection.execute(
            "SELECT batch_index,request_snapshot,response FROM meeting_topic_structure_batches "
            "WHERE structure_id=%s AND status='READY' ORDER BY batch_index,attempt", (structure_id,),
        ).fetchall()
        consolidated = False
        final_responses = []
        for index, request, response in responses:
            if index == CONSOLIDATION_BATCH:
                final_responses.append(response)
            elif index < 100000:
                facets.extend(validate_response(response, request['atoms']))
        base_facets = facets
        for response in final_responses:
            try:
                facets = apply_consolidation(base_facets, response)
                consolidated = True
            except ValueError:
                # An earlier consolidation may precede a repaired source batch.
                continue
        covered = {f['atom_id'] for f in base_facets}
        rejected = [{'atom_id': a['id'], 'evidence_id': a['evidence_id'], 'reason': 'MODEL_VALIDATION_REVIEW'}
                    for a in snapshot['atoms'] if a['id'] not in covered]
        from ..services.structure_review import apply_reviews as apply_structure_reviews, annotate_review_state, DOCUMENT_PROFILE, VERIFY_PROFILE
        facets, reviewed = apply_structure_reviews(facets, responses)
        projected = materialize(item['brief'], snapshot, facets, rejected, str(structure_id))
        reviewed_documents = {a['id'] for _, request, _ in responses
                              if request.get('profile') == DOCUMENT_PROFILE for a in request['atoms']}
        verified_atoms = {a['id'] for _, request, _ in responses
                          if request.get('profile') == VERIFY_PROFILE for a in request['atoms']}
        annotate_review_state(projected, reviewed, reviewed_documents, verified_atoms)
        projected['topic_structure']['consolidation_status'] = 'COMPLETED' if consolidated else 'PENDING'
        from ..services.meeting_topic_groups import _ontology_match, TARGET_ONTOLOGY
        from ..services.ontology_source_context import attach_ontology_source_context
        from ..services.ontology_semantic import apply_reviews
        pending_ids = {t['id'] for t in projected.get('topics', []) if not _ontology_match(t)}
        projected = attach_ontology_source_context(projected, snapshot, pending_ids)
        from ..services.structured_narrative import apply as apply_narrative
        from ..services.report_parent_review import apply as apply_parent_review
        return apply_parent_review(
            apply_narrative(apply_reviews(projected, responses, TARGET_ONTOLOGY), responses, snapshot),
            responses, snapshot)

    def existing(self, item: dict[str, Any]) -> tuple | None:
        return self.connection.execute(
            "SELECT id,result->>'blocked_profile',result ? 'blocked_profile' AND source_snapshot='{}'::jsonb "
            "FROM meeting_topic_structures "
            "WHERE meeting_brief_id=%s AND source_hash=%s AND version=%s",
            (item['brief_id'], source_hash(item['brief']), STRUCTURE_VERSION),
        ).fetchone()

    def start(self, item: dict[str, Any], snapshot: dict[str, Any]) -> Any:
        return self.connection.execute(
            "INSERT INTO meeting_topic_structures "
            "(id,meeting_brief_id,source_hash,version,status,source_snapshot) "
            "VALUES (%s,%s,%s,%s,'PROCESSING',%s) "
            "ON CONFLICT(meeting_brief_id,source_hash,version) DO UPDATE "
            "SET source_snapshot=CASE WHEN meeting_topic_structures.source_snapshot='{}'::jsonb "
            "THEN excluded.source_snapshot ELSE meeting_topic_structures.source_snapshot END, "
            "updated_at=now() RETURNING id",
            (uuid.uuid4(), item['brief_id'], source_hash(item['brief']),
             STRUCTURE_VERSION, Jsonb(snapshot)),
        ).fetchone()[0]

    def snapshot(self, structure_id: Any) -> dict[str, Any]:
        return self.connection.execute(
            "SELECT source_snapshot FROM meeting_topic_structures WHERE id=%s",
            (structure_id,),
        ).fetchone()[0]

    def prepare_windows(self, structure_id: Any, broadcast_id: Any, snapshot: dict[str, Any]) -> None:
        atoms = snapshot['atoms']
        if snapshot.get('window_profile') or not any(a['offset'] and len(a['segment_ids']) > 128 for a in atoms):
            return
        from ..services.transcript_presentation import expand_source_speaker_segments
        originals = {a['id']: (a['segment_ids'], a['revision_ids']) for a in atoms}
        revisions = {r for a in atoms for r in a['revision_ids']}
        records = self.connection.execute(
            "SELECT s.id,r.id,r.text,r.source_payload->'speaker_segments' "
            "FROM transcript_segment_revisions r JOIN transcript_segments s ON s.id=r.segment_id "
            "WHERE s.broadcast_id=%s AND r.id=ANY(%s::uuid[])", (broadcast_id, list(revisions)),
        )
        texts = {}
        for seg, rev, text, parts in records:
            key = (str(seg), str(rev))
            texts[key] = text.strip()
            if parts:
                pieces = expand_source_speaker_segments([{'segment_id': seg, 'source_speaker_segments': parts}])
                for p in pieces:
                    if p.get('text'):
                        texts[str(p['segment_id']), str(rev)] = p['text'].strip()
        narrow_legacy_windows(snapshot, texts)
        by_id = {a['id']: a for a in atoms}
        hashes = self.connection.execute(
            "SELECT DISTINCT request_hash FROM meeting_topic_structure_attempts WHERE structure_id=%s "
            "AND batch_index<100000", (structure_id,),
        ).fetchall()
        for (key,) in hashes:
            request = self.connection.execute(
                "SELECT request_snapshot FROM meeting_structure_requests WHERE request_hash=%s AND window_request IS NULL",
                (key,),
            ).fetchone()
            if request is None:
                continue
            request = request[0]
            for old in request['atoms']:
                new = by_id.get(old['id'])
                if (not new or originals[old['id']] != (old['segment_ids'], old['revision_ids'])
                        or any(old.get(k) != v for k, v in new.items() if k not in ('segment_ids', 'revision_ids'))):
                    raise SourceWindowMismatch('SOURCE_BATCH_MISMATCH')
                old.update(segment_ids=new['segment_ids'], revision_ids=new['revision_ids'])
            self.connection.execute("UPDATE meeting_structure_requests SET window_request=%s WHERE request_hash=%s",
                                    (Jsonb(request), key))
        self.connection.execute(
            "UPDATE meeting_topic_structures SET original_source_snapshot=source_snapshot,source_snapshot=%s,"
            "updated_at=now() WHERE id=%s AND original_source_snapshot IS NULL", (Jsonb(snapshot), structure_id),
        )

    def review_history(
        self, structure_id: Any, profiles: list[str], *, ontology_start: int | None = None,
    ) -> list[dict[str, Any]]:
        """Only the admission scan uses this subset. Processing still reads full history."""
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        # A successful structural review remains authoritative across days.
        # Ontology admission only counts failed attempts for the current UTC day.
        if ontology_start is None:
            predicate = "(status='READY' OR created_at IS NULL OR created_at >= %s)"
            args = (structure_id, today, profiles)
        else:
            predicate = "status='FAILED' AND batch_index >= %s AND (created_at IS NULL OR created_at >= %s)"
            args = (structure_id, ontology_start, today, profiles)
        # The batches view joins to the shared request archive. Restrict the
        # structure first so a hash join cannot unpack every archived JSON
        # request for each report when evaluating the profile filter.
        rows = self.connection.execute(
            f"""WITH scoped AS MATERIALIZED (
                    SELECT batch_index, attempt, status, error_code, request_snapshot, created_at
                    FROM meeting_topic_structure_batches WHERE structure_id=%s AND {predicate}
                )
                SELECT * FROM scoped WHERE request_snapshot->>'profile'=ANY(%s::text[])
                ORDER BY batch_index, attempt""",
            args,
        ).fetchall()
        keys = ('index', 'attempt', 'status', 'error', 'request', 'created_at')
        return [dict(zip(keys, row, strict=True)) for row in rows]

    def batches(self, structure_id: Any) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT batch_index,attempt,status,response,error_code,request_snapshot,created_at,usage_metadata FROM "
            "meeting_topic_structure_batches WHERE structure_id=%s ORDER BY batch_index,attempt",
            (structure_id,),
        ).fetchall()
        return [dict(zip(('index','attempt','status','response','error','request','created_at','usage'), r, strict=True)) for r in rows]

    def record(self, structure_id: Any, index: int, attempt: int, request: dict[str, Any],
               response: dict[str, Any], metadata: dict[str, Any], error: str | None) -> None:
        self.connection.execute(
            "INSERT INTO meeting_topic_structure_batches "
            "(id,structure_id,batch_index,attempt,status,request_snapshot,response,usage_metadata,error_code) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (uuid.uuid4(), structure_id, index, attempt, 'FAILED' if error else 'READY',
             Jsonb(request), Jsonb(response), Jsonb(metadata), error),
        )

    def finish(self, structure_id: Any, result: dict[str, Any]) -> None:
        # All readers reconstruct the report from immutable batches. Duplicating
        # the rendered report here can exceed the single JSONB container limit.
        meta = result['topic_structure']
        receipt = {key: meta[key] for key in ('revision_id', 'source_hash', 'source_atom_count',
                                              'classified_atom_count', 'issue_count', 'parent_count')}
        receipt['storage_profile'] = WINDOW_PROFILE
        self.connection.execute(
            "UPDATE meeting_topic_structures SET result=%s,status='READY',updated_at=now() "
            "WHERE id=%s AND status <> 'READY'", (Jsonb(receipt), structure_id),
        )

    def block_storage(self, item: dict[str, Any], reason: str) -> None:
        self.connection.execute(
            "INSERT INTO meeting_topic_structures(id,meeting_brief_id,source_hash,version,status,source_snapshot,result) "
            "VALUES (%s,%s,%s,%s,'FAILED','{}',%s) ON CONFLICT(meeting_brief_id,source_hash,version) "
            "DO UPDATE SET status='FAILED',result=excluded.result,updated_at=now()",
            (uuid.uuid4(), item['brief_id'], source_hash(item['brief']), STRUCTURE_VERSION,
             Jsonb({'blocked_profile': WINDOW_PROFILE, 'reason': reason})),
        )

    def mark_review_required(self, structure_id: Any) -> None:
        self.connection.execute(
            "UPDATE meeting_topic_structures SET status='FAILED',updated_at=now() WHERE id=%s",
            (structure_id,),
        )
