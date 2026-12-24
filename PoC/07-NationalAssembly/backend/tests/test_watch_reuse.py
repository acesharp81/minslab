"""Use only an empty migrated PostgreSQL instance supplied by test_watch_isolated.sh."""
import os
from datetime import datetime, timedelta, timezone
import uuid

import psycopg
import pytest

from app.db import watch_reuse as reuse
from app.db.live_repository import LiveRepository, LiveBroadcastObservation, CaptionRevision
from app.db.watch_lifecycle_repository import WatchLifecycleRepository
from app.db.watch_repository import WatchRepository
from app.db.watch_test_repository import WatchTestRepository
from app.ingestion.watch_worker import process_revisions


def test_release_guard_distinguishes_recess_from_finished_report():
    from test_guarded_watch import guard

    url = os.environ.get("WATCH_TEST_DATABASE_URL", "")
    if not url.startswith("postgresql://postgres@/watch_trial?host="):
        pytest.skip("requires the isolated watch test runner")
    # Exercise the deployed SELECT itself, without touching any persistent rows.
    query = """
    WITH live_broadcasts AS (
      SELECT 1 id, 'assembly.webcast.go.kr' source_system, %(stage)s::text lifecycle_status,
             %(capture)s::text capture_status, now()-%(age)s::interval ended_at,
             now()-interval '4 hours' last_caption_received_at),
    watch_broadcast_signals AS (
      SELECT 1 broadcast_id, 'RECESS' state, now()-%(signal)s::interval observed_at),
    meeting_brief_progress AS (
      SELECT 1 broadcast_id, %(brief)s::text status, now()-%(update)s::interval updated_at,
             441 total_utterances, %(done)s::int processed_utterances WHERE %(exists)s),
    watch_sessions AS (SELECT 1 id, 1 broadcast_id),
    watch_topic_episodes AS (SELECT 1 session_id, %(episode)s::text status),
    transcript_segment_revisions AS (SELECT 100 event_cursor),
    watch_worker_state AS (SELECT 'watch-alerts' worker_name, %(cursor)s::int event_cursor)
    """ + guard.SQL
    defaults = dict(stage="ENDED", capture="COMPLETED", age="3 hours", signal="4 hours",
                    brief="COMPLETED", update="2 hours", done=441, exists=True,
                    episode="CLOSED", cursor=100)
    with psycopg.connect(url) as db:
        assert db.execute("select current_database()").fetchone()[0] == "watch_trial"
        assert db.execute(query, defaults).fetchone() == (0, 0, 0)
        for change in (dict(stage="LIVE"), dict(age="65 minutes"), dict(signal="2 hours"),
                       dict(signal="3 hours"), dict(capture="CAPTURING"), dict(done=440),
                       dict(update="4 hours"), dict(exists=False), dict(brief="PENDING"),
                       dict(episode="WAITING"), dict(episode="OPEN"), dict(cursor=99)):
            assert db.execute(query, {**defaults, **change}).fetchone() != (0, 0, 0), change


def test_switches_are_local_and_fail_closed(tmp_path, monkeypatch):
    path = tmp_path / 'modes'
    monkeypatch.setattr(reuse, 'CONTROL', path)
    monkeypatch.setattr(reuse, 'HEARTBEAT', tmp_path / 'beat')
    for key, value in [('_enabled',set()),('_disabled',False),('_next_check',0.)]:
        monkeypatch.setattr(reuse, key, value)
    reuse.begin_cycle()
    assert not reuse._enabled
    path.write_text(' '.join(sorted(reuse.FLAGS)))
    reuse.begin_cycle()
    assert reuse._enabled == reuse.FLAGS
    path.write_text('unrecognized')
    reuse.begin_cycle()
    assert not reuse._enabled
    path.write_text('matches')
    reuse.begin_cycle()
    reuse.heartbeat(False, 2)
    reuse.begin_cycle()
    assert reuse._disabled and not reuse._enabled


@pytest.fixture
def sample(monkeypatch):
    url = os.environ.get("WATCH_TEST_DATABASE_URL", "")
    if not url.startswith("postgresql://postgres@/watch_trial?host="):
        pytest.skip("requires the isolated watch test runner")
    with psycopg.connect(url) as db:
        assert db.execute("select current_database()").fetchone()[0] == 'watch_trial'
        monkeypatch.setattr(reuse, '_enabled', set(reuse.FLAGS))
        monkeypatch.setattr(reuse, '_disabled', False)
        monkeypatch.setattr(reuse, '_next_check', float('inf'))
        repo, live = WatchRepository(db), LiveRepository(db)
        sub, _ = repo.create_subscriber()
        repo.create_rule(sub, name='AI', include_terms=['AI'], exclude_terms=[],
                         institution=None, committee_name=None)
        start = datetime.now(timezone.utc) - timedelta(days=3)
        db.execute("UPDATE watch_rules SET starts_at=%s WHERE subscriber_id=%s",
                   (start-timedelta(minutes=1),sub))
        src = WatchTestRepository._source
        bid = live.observe_broadcast(LiveBroadcastObservation(
            'LEGISLATURE',str(uuid.uuid4()),'예산결산특별위원회','검증 회의','READY_TO_CAPTURE',
            'wss://example.test/1',None,start,src('start', {}, start)))
        def emit(n, text):
            t = start + timedelta(seconds=n)
            live.append_caption_revision(bid,CaptionRevision('smi-'+str(n), text, '의원', True, t, {},
                src(str(n), {'n':n},t)))
            process_revisions(db)
        emit(1, 'AI 교육을 확대하고')
        yield db, repo, live, bid, emit, start
        db.rollback()


def test_preserve_only_identical_session_and_refresh_changed_answer(sample, monkeypatch):
    db, repo, _, bid, emit, _ = sample
    def stored():
        return db.execute("""SELECT m.id,m.excerpt,m.session_id,m.matched_at,m.revision_id,
            m.matched_term,m.speaker_label,m.segment_id,m.detection_event_id FROM watch_matches m
            JOIN watch_sessions s ON s.id=m.session_id WHERE s.broadcast_id=%s""",(bid,)).fetchall()
    before=stored()
    assert len(before)==1
    repo.rebuild_bundle_matches(bid)
    assert stored()==before
    emit(2, '내년 예산을 확보하겠습니다.')
    corrected=stored()
    assert corrected[0][0]!=before[0][0] and '내년 예산' in corrected[0][1]
    repo.rebuild_bundle_matches(bid)
    assert stored()==corrected
    db.execute('UPDATE watch_sessions SET report_summary_requested_at=now() WHERE broadcast_id=%s',(bid,))
    repo.rebuild_bundle_matches(bid)
    assert stored()[0][0]!=corrected[0][0]
    monkeypatch.setattr(reuse,'_enabled',set())
    repo.rebuild_bundle_matches(bid)
    assert stored()[0][1:]==corrected[0][1:]


def test_late_captions_recess_and_resumption_force_original_path(sample, monkeypatch):
    db,_,live,bid,emit,start=sample
    at=start+timedelta(minutes=5)
    live.finish_broadcast(bid,at)
    lifecycle=WatchLifecycleRepository(db)
    rows=[(bid,at)]
    assert reuse.pending_ends(db,rows)==rows
    def close():
        lifecycle.record_boundary(bid,'ENDED',at,{'method':'BROADCAST_LIFECYCLE'})
        db.execute("""UPDATE watch_topic_episodes SET status='CANCELED' WHERE session_id IN
           (SELECT id FROM watch_sessions WHERE broadcast_id=%s)""",(bid,))
    close()
    assert reuse.pending_ends(db,rows)==[]
    monkeypatch.setattr(reuse, '_next_check', 0.)
    assert reuse.pending_ends(db, rows) == rows
    assert reuse.pending_ends(db, rows) == []
    emit(55,'추가 자막')
    assert reuse.pending_ends(db,rows)==rows
    close()
    assert reuse.pending_ends(db,rows)==[]
    db.execute("INSERT INTO watch_broadcast_signals VALUES (%s,'RECESS',now())",(bid,))
    assert reuse.pending_ends(db,rows)==rows
    db.execute("UPDATE live_broadcasts SET lifecycle_status='LIVE',ended_at=NULL WHERE id=%s",(bid,))
    assert reuse.pending_ends(db,rows)==rows


def test_query_failure_rolls_back_only_savepoint(sample,monkeypatch):
    db,_,_,bid,_,start=sample
    monkeypatch.setattr(reuse,'STABLE_SQL','SELECT division FROM missing_fixture WHERE id=ANY(%s)')
    assert reuse.pending_ends(db,[(bid,start)])==[(bid,start)]
    assert reuse._disabled and db.execute('select 1').fetchone()==(1,)


def test_idle_polls_do_not_consume_the_full_reconcile_deadline(monkeypatch, tmp_path):
    from unittest.mock import Mock, MagicMock
    control = tmp_path / "modes"
    control.write_text("boundaries")
    monkeypatch.setattr(reuse, "CONTROL", control)
    monkeypatch.setattr(reuse, "_disabled", False)
    monkeypatch.setattr(reuse, "_enabled", set())
    monkeypatch.setattr(reuse, "_next_check", 0.)
    clock = Mock(return_value=1.)
    monkeypatch.setattr(reuse, "time", Mock(monotonic=clock))
    db = MagicMock()
    ended = [(uuid.uuid4(), datetime.now(timezone.utc))]
    db.execute.return_value.fetchall.return_value = ended
    reuse.begin_cycle()
    assert reuse.pending_ends(db, ended) == ended
    clock.return_value = 895.
    reuse.begin_cycle()
    assert reuse.pending_ends(db, ended) == []
    clock.return_value = 901.
    reuse.begin_cycle()
    assert reuse.pending_ends(db, []) == []
    clock.return_value = 910.
    reuse.begin_cycle()
    assert reuse.pending_ends(db, ended) == ended
    assert reuse.pending_ends(db, ended) == []
    assert db.execute.call_count == 2


def test_projection_preserves_latest_event_and_first_segment_per_rule():
    sessions = [('one', 'a'), ('two', 'b'), ('three', 'c')]
    turns = [dict(segment_ids=[1, 2], text='첫 발언', speaker_label='의원'),
             dict(segment_ids=[3], text='후속 답변')]
    events = [('a', 'e1', 1, 'r1', '질의', 1), ('a', 'e2', 2, 'r2', '답변', 2),
              ('a', 'e3', 1, 'r3', '정정', 3), ('b', 'e4', 2, 'r4', '검색', 4),
              ('b', 'e5', 3, 'r5', '검색', 5)]
    assert reuse.project_detections(sessions, turns, events) == {
        'one': [('e3', 1, 'r3', '의원', '첫 발언', '정정', 3)],
        'two': [('e4', 2, 'r4', '의원', '첫 발언', '검색', 4),
                ('e5', 3, 'r5', None, '후속 답변', '검색', 5)],
        'three': [],
    }


def test_unchanged_incomplete_scope_skips_only_until_version_changes(sample, monkeypatch):
    from unittest.mock import Mock
    from app.db.summary_repository import SummaryRepository
    db, _, live, bid, emit, start = sample
    monkeypatch.setattr(reuse, "_waits", {})
    end = start + timedelta(minutes=3)
    live.finish_broadcast(bid, end)
    life = WatchLifecycleRepository(db)
    life.record_boundary(bid, 'ENDED', end, {'method': 'BROADCAST_LIFECYCLE'})
    bound, cutoff = db.execute("SELECT id,cutoff_cursor FROM watch_meeting_boundaries WHERE broadcast_id=%s",
                               (bid,)).fetchone()
    sub = db.execute("SELECT subscriber_id FROM watch_sessions WHERE broadcast_id=%s", (bid,)).fetchone()[0]
    life.utterances = Mock(wraps=life.utterances)
    now = datetime.now(timezone.utc)
    assert not life.finalize_boundaries(now)
    life.utterances.assert_not_called()  # Episode is not yet closed.
    db.execute("UPDATE watch_topic_episodes SET status='CLOSED',closed_at=now() WHERE boundary_id=%s", (bound,))
    assert not life.finalize_boundaries(now)
    assert life.utterances.call_count == 1 and sub in reuse._waits[bound][2]
    assert not life.finalize_boundaries(now)
    assert life.utterances.call_count == 1
    # Never transfer an incomplete decision to another subscriber.
    assert not reuse.already_waiting(reuse._waits[bound][2], uuid.uuid4())
    reuse._waits[bound] = (0., *reuse._waits[bound][1:])
    assert not life.finalize_boundaries(now)
    assert life.utterances.call_count == 2
    assert not reuse.unresolved_subscribers(db, bound, bid, cutoff + 1)
    assert not life.finalize_boundaries(now)
    assert life.utterances.call_count == 3
    db.execute("UPDATE watch_rules SET current_revision=current_revision+1 WHERE subscriber_id=%s", (sub,))
    assert not life.finalize_boundaries(now)
    assert life.utterances.call_count == 3
    assert not reuse.unresolved_subscribers(db, bound, bid, cutoff)
    db.execute("UPDATE watch_rules SET current_revision=current_revision-1 WHERE subscriber_id=%s", (sub,))
    assert not life.finalize_boundaries(now)
    assert life.utterances.call_count == 4
    # Supplying a missing summary invalidates the negative result immediately.
    u, = life.utterances(bid, "ENDED", cutoff=cutoff)
    SummaryRepository(db).save_many(bid, [{
        **u, 'original_char_count': len(u['text']), 'summary': 'AI 교육 확대를 논의했다.',
        'live_insight': {'topic': '교육', 'topic_key': '교육'},
    }], provider='openai', model='gpt-5.4-mini', prompt_version='test')
    assert life.finalize_boundaries(now) == 1
    assert life.finalize_boundaries(now) == 0
    assert not reuse._disabled
    assert db.execute("SELECT count(*) FROM watch_dispatches WHERE subscriber_id=%s AND stage=3",
                      (sub,)).fetchone() == (1,)


def test_old_wait_bypass_for_caption_recess_and_live(sample, monkeypatch):
    db, _, live, bid, emit, start = sample
    monkeypatch.setattr(reuse, "_waits", {})
    end = start + timedelta(minutes=3)
    live.finish_broadcast(bid, end)
    life = WatchLifecycleRepository(db)
    life.record_boundary(bid, 'ENDED', end, {'method': 'BROADCAST_LIFECYCLE'})
    bound, cutoff = db.execute("SELECT id,cutoff_cursor FROM watch_meeting_boundaries WHERE broadcast_id=%s",
                               (bid,)).fetchone()
    db.execute("UPDATE watch_topic_episodes SET status='CLOSED',closed_at=now() WHERE boundary_id=%s", (bound,))
    def waiting():
        return reuse.unresolved_subscribers(db, bound, bid, cutoff)
    waiting().add('a')
    assert waiting() == {'a'}
    emit(55, '추가 자막')
    assert not waiting()
    waiting().add('b')
    db.execute("INSERT INTO watch_broadcast_signals VALUES (%s,'RECESS',now())", (bid,))
    assert not waiting() and bound not in reuse._waits
    db.execute("DELETE FROM watch_broadcast_signals WHERE broadcast_id=%s", (bid,))
    db.execute("UPDATE live_broadcasts SET lifecycle_status='LIVE',ended_at=NULL WHERE id=%s",(bid,))
    assert not waiting() and bound not in reuse._waits
