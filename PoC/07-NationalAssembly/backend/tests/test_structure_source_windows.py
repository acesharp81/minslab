from copy import deepcopy
from unittest.mock import MagicMock

import pytest

from app.db.topic_structure_repository import TopicStructureRepository
from app.ingestion.report_finalization import deferred_outcome
from app.services.topic_structure import (
    SourceWindowMismatch, build_snapshot, narrow_legacy_windows, snapshot_evidence_items,
    source_window, validate_response,
)
from app.services.transcript_presentation import group_transcript_segments


def test_unknown_speaker_marathon_reuses_existing_assignments_and_exact_sources():
    captions = [{'segment_id': str(i), 'revision_id': f'r{i}', 'text': f'근거 {i}번',
                 'cursor': i, 'source_speaker_label': None} for i in range(10517)]
    turn, = group_transcript_segments(captions, include_segment_ends=True)
    brief = {'topics': [{'id': 't', 'evidence_ids': [turn['utterance_id']]}]}
    item = {'brief_id': 'brief', 'transcript_hash': 'transcript', 'brief': brief}
    snapshot = build_snapshot(item, [turn])
    ends = turn.pop('segment_ends')
    legacy = build_snapshot(item, [turn])
    old_ids = [a['id'] for a in legacy['atoms']]
    response = {'assignments': {i: [{'span_index': 0, 'parent': '예산', 'issue': '질의', 'role': 'QUESTION'}]
                                for i in old_ids}}
    texts = {(s['segment_id'], s['revision_id']): s['text'] for s in captions}
    narrow_legacy_windows(legacy, texts)
    assert legacy == snapshot
    spans = validate_response(response, snapshot['atoms'])
    assert len(spans) == len(old_ids)
    for atom, span in zip(snapshot['atoms'], spans):
        window = source_window(ends, atom['offset'], atom['offset'] + len(atom['text']))
        assert atom['segment_ids'] == turn['segment_ids'][window]
        assert span['quote'] == turn['text'][span['start']:span['end']]
    assert sum(len(a['revision_ids']) for a in snapshot['atoms']) < 1.1 * len(captions)
    rebuilt, = snapshot_evidence_items(snapshot, [turn['utterance_id']])
    for key in ('text', 'revision_ids', 'segment_ids', 'content_hash'):
        assert rebuilt[key] == turn[key]


def test_legacy_projection_rejects_changed_revision_text():
    turn, = group_transcript_segments([{'text': '원문', 'segment_id': 'a:0', 'revision_id': 'r'}])
    snapshot = build_snapshot({'brief_id': 'b', 'transcript_hash': 'h',
                               'brief': {'topics': [{'evidence_ids': ['a:0']}]}}, [turn])
    before = deepcopy(snapshot)
    with pytest.raises(SourceWindowMismatch, match='SOURCE_TEXT_HASH'):
        narrow_legacy_windows(snapshot, {('a:0', 'r'): '다른 버전'})
    assert snapshot == before


def test_window_separator_at_exclusive_end_preserves_only_overlapping_captions():
    assert source_window([2, 6], 0, 3) == slice(0, 1)
    assert source_window([2, 6], 2, 4) == slice(1, 2)
    assert source_window([2, 6], 1, 4) == slice(0, 2)


def test_bounded_structure_receipt_and_shared_retry_gate():
    c = MagicMock()
    meta = dict(revision_id='s', source_hash='h', source_atom_count=50, classified_atom_count=50,
                issue_count=20, parent_count=7, procedure=['large array'] * 50000)
    repo = TopicStructureRepository(c)
    repo.finish('s', {'topic_structure': meta, 'topics': ['unused'] * 100000})
    receipt = c.execute.call_args.args[1][0].obj
    assert len(str(receipt)) < 512
    assert receipt['classified_atom_count'] == 50
    c.execute.return_value.fetchone.return_value = ('STORAGE_BLOCKED', 7, 0, 0)
    assert repo._build_progress({'brief': {}, 'brief_id': 'b'})['status'] == 'STORAGE_BLOCKED'
    assert deferred_outcome({'status': 'STORAGE_BLOCKED'})['wait_reason'] == 'STRUCTURE_STORAGE_REVIEW'


def test_postgres_legacy_projection_and_attempt_roundtrip():
    import os
    from uuid import uuid4
    import psycopg
    from psycopg import sql
    from psycopg.types.json import Jsonb
    from app.db.migrate import MIGRATIONS_DIR
    from app.db.connection import psycopg_dsn

    url = os.getenv('SHARED_TEST_DATABASE_URL')
    if not url:
        pytest.skip('explicit test database required')
    with psycopg.connect(psycopg_dsn(url)) as c:
        schema = sql.Identifier('test_window_' + uuid4().hex)
        c.execute(sql.SQL('CREATE SCHEMA {}').format(schema))
        c.execute(sql.SQL('SET LOCAL search_path TO {}').format(schema))
        c.execute('CREATE TABLE meeting_briefs(id uuid PRIMARY KEY)')
        for version in ('0053', '0064', '0069'):
            c.execute(next(MIGRATIONS_DIR.glob(version + '_*.sql')).read_text())
        item = {'brief_id': uuid4(), 'brief': {}}
        c.execute('INSERT INTO meeting_briefs VALUES (%s)', (item['brief_id'],))
        repo = TopicStructureRepository(c)
        repo.block_storage(item, 'SOURCE_WINDOW_MISMATCH')
        assert repo._build_progress(item)['status'] == 'STORAGE_BLOCKED'
        sid = repo.start(item, {'atoms': []})
        raw, compact = {'atoms': ['original']}, {'atoms': ['window']}
        repo.record(sid, 0, 1, raw, {'ok': True}, {}, None)
        c.execute('UPDATE meeting_structure_requests SET window_request=%s', (Jsonb(compact),))
        repo.record(sid, 0, 2, raw, {}, {}, 'FAILED_RESPONSE')
        assert [h['request'] for h in repo.batches(sid)] == [compact, compact]
        assert c.execute('SELECT request_snapshot FROM meeting_structure_requests').fetchall() == [(raw,)]
        c.rollback()
