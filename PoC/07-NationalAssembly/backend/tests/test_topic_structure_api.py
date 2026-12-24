from contextlib import contextmanager
from copy import deepcopy
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.main import ended_live_broadcast_brief, ended_live_broadcast_brief_markdown
from app.db.topic_structure_repository import TopicStructureRepository


def test_workspace_live_list_reads_broadcasts_without_caption_queries():
    from app.db.live_repository import LiveRepository
    from app.main import live_transcript_snapshot_response
    import json
    c = MagicMock()
    c.execute.return_value.fetchall.return_value = [(uuid4(), 'external', '본회의', '회의', 'LIVE',
        'assembly.webcast.go.kr', 'CAPTURING', None, None, None, None, None, None, None, None)]
    assert LiveRepository(c).active_transcript_snapshot(broadcasts_only=True)['broadcasts'][0]['title'] == '회의'
    assert c.execute.call_count == 1 and 'transcript_segment_revisions' not in c.execute.call_args.args[0]
    with patch('app.main.connect') as opened:
        opened.return_value.__enter__.return_value = c
        response = live_transcript_snapshot_response(broadcast_id=uuid4(), broadcasts_only=True)
        assert list(json.loads(response.body)) == ['broadcasts']


def test_screen_detail_shares_default_view_and_keeps_citation_navigation():
    from app.services.report_presentation import report_screen_record
    brief = {'topics': [{'id': 't', 'evidence_span': {'start': 1, 'end': 6, 'revision_ids': ['r']}}]}
    copy = deepcopy(brief)
    record = {'structured_brief': brief, 'brief': brief, 'provisional_brief': {'topics': []}}
    with patch('app.main.ended_live_broadcast_brief', return_value=record):
        from app.main import ended_live_broadcast_brief_response
        import json
        rendered = json.loads(ended_live_broadcast_brief_response(uuid4(), screen=True).body)
    assert rendered == report_screen_record(record)
    assert rendered['brief_aliases'] == ['structured_brief'] and 'structured_brief' not in rendered
    assert rendered['brief']['topics'][0]['evidence_span'] == {'start': 1, 'end': 6}
    assert brief == copy


def test_summary_excerpts_validate_offsets_and_source_point_membership():
    from app.services.report_presentation import cited_summary_excerpts
    atom = dict(id='a', evidence_id='u', content_hash='h', text='원문 확인', sequence=1, offset=2050)
    span = dict(atom_id='a', evidence_id='u', content_hash='h', quote='확인', start=2053, end=2055)
    points = [{'id': key, 'evidence_span': span} for key in ('p1', 'p2')]
    brief, snapshot = {'topics': [{'id': 't1', 'speaker_points': points}]}, {'atoms': [atom]}
    entity = {'source_point_ids': ['p1', 'p2']}
    rows = cited_summary_excerpts(brief, snapshot, {'speaker_points': [entity]}, entity_type='summary_topic')
    assert len(rows) == 1 and rows[0]['text'] == '확인' and rows[0]['start'] == 2053
    assert cited_summary_excerpts(brief, snapshot, {'source_point_ids': ['p3']}, entity_type='summary_speaker') == []
    group = {'id': 'structured-group', 'topic_ids': ['t1'], 'evidence_ids': ['u']}
    brief['topics'].append({'id': 't2', 'speaker_points': [{'id': 'p3'}]})
    assert cited_summary_excerpts(brief, snapshot, group, entity_type='topic_group') == rows
    assert cited_summary_excerpts(brief, snapshot, {**group, 'evidence_ids': ['u', 'other']}, entity_type='topic_group') == []
    span['start'] += 1
    assert cited_summary_excerpts(brief, snapshot, entity, entity_type='summary_speaker') == []
    assert cited_summary_excerpts(brief, snapshot, group, entity_type='topic_group') == []


def test_source_supplement_uses_versioned_turns_and_rejects_hash_mismatch():
    from app.main import meeting_report_source_supplement
    from app.services.meeting_brief import meeting_transcript_hash
    from app.services.transcript_presentation import utterance_content_hash
    from fastapi import HTTPException
    import pytest
    from datetime import datetime, timezone
    bid, sid, seg, rev = (uuid4() for _ in range(4))
    source = '투표 결과를 선포합니다.'
    fingerprint = meeting_transcript_hash([{'utterance_id': str(seg), 'content_hash': utterance_content_hash(source)}])
    for key in (fingerprint, 'changed'):
        c = MagicMock()
        record = MagicMock()
        record.fetchone.return_value = (7, key, {'atoms': [], 'transcript_hash': fingerprint})
        c.execute.side_effect = [record, [(seg, rev, 7, 'smi-7', datetime.now(timezone.utc), source, None, True, None)]]
        with patch('app.main.connect') as opened:
            opened.return_value.__enter__.return_value = c
            if key == fingerprint:
                result = meeting_report_source_supplement(bid, sid)
                assert [r['text'] for r in result['items']] == [source]
            else:
                with pytest.raises(HTTPException) as exc:
                    meeting_report_source_supplement(bid, sid)
                assert exc.value.status_code == 409


def test_report_serves_completed_structure_and_preserves_original():
    broadcast, brief_id = uuid4(), uuid4()
    original = {'headline': '기존 제목', 'topics': [], 'tasks': []}
    structured = {'headline': '기존 제목', 'topics': [{'id': 'structured-topic-a', 'title': '새 쟁점'}],
                  'topic_structure': {'consolidation_status': 'COMPLETED'}}
    item = {'brief_id': brief_id, 'broadcast_id': broadcast, 'brief': original}
    @contextmanager
    def connection(_):
        c = MagicMock()
        c.execute.return_value.fetchone.return_value = ('EXECUTIVE',)
        yield c
    with patch('app.main.connect', connection), \
         patch('app.main.MeetingBriefRepository') as repository, \
         patch('app.main.TopicStructureRepository') as structures, \
         patch('app.main.LiveRepository') as live, \
         patch('app.main.OfficialIntegrationRepository') as integrations, \
         patch('app.main._public_meeting_brief', return_value=deepcopy(item)):
        repository.return_value.latest.return_value = item
        repository.return_value.progress.return_value = None
        structures.return_value.ready_current.return_value = structured
        live.return_value.broadcast_official_context.return_value = None
        integrations.return_value.latest_for_brief.return_value = None
        result = ended_live_broadcast_brief(broadcast)
    assert result['default_brief_view'] == 'STRUCTURED'
    assert result['brief'] is structured
    assert result['provisional_brief']['headline'] == original['headline']
    assert original == {'headline': '기존 제목', 'topics': [], 'tasks': []}


def test_markdown_structure_view_keeps_selected_grouping():
    structure = {'headline': '제목', 'summary': '', 'topic_structure': {'version': 'v'},
                 'topics': [{'id': 'structured-topic-a', 'title': '법원 안전',
                             'summary': '원문 근거', 'evidence_ids': ['u1']}],
                 'topic_groups': [{'title': '원문 기반 상위 주제', 'topic_ids': ['structured-topic-a']}],
                 'tasks': []}
    with patch('app.main.ended_live_broadcast_brief', return_value={
        'brief': {'headline': '공식 요약'}, 'structured_brief': structure,
        'authority_status': 'OFFICIAL',
    }):
        response = ended_live_broadcast_brief_markdown(uuid4(), view='structured')
    text = response.body.decode()
    assert '원문 기반 상위 주제' in text
    assert 'PROVISIONAL' in text
    assert 'OFFICIAL' not in text


def test_failed_structure_is_review_required_not_processing_forever():
    connection = MagicMock()
    connection.execute.return_value.fetchone.return_value = ('FAILED', 0, 0, 0)
    result = TopicStructureRepository(connection).progress({'brief_id': uuid4(), 'brief': {}})
    assert result['status'] == 'REVIEW_REQUIRED'
