"""Protect review selection and caption ownership without network or DB access."""
from copy import deepcopy
from unittest.mock import Mock

import pytest

from app.services import structure_review as review
from app.services.transcript_presentation import apply_speaker_overrides


def test_completed_report_skips_both_source_queries():
    brief = {"topic_structure": {"uncertain": [], "document_requests": [
        {"related_topic_ids": ["already-linked"]}]}}
    load = Mock(side_effect=AssertionError("unnecessary DB read"))
    assert review.review_candidates(brief, load, load) == []
    load.assert_not_called()


@pytest.mark.parametrize("profile", [
    review.PROFILE, review.VERIFY_PROFILE, review.DOCUMENT_PROFILE, review.LABEL_PROFILE,
])
def test_review_scan_preserves_each_candidate_and_retry_state(profile):
    structure = {"uncertain": []}
    brief = {"topic_structure": structure}
    item = {"atom_id": "a", "quote": "국회 질의 " * 20}
    if profile == review.LABEL_PROFILE:
        brief["topics"] = [{"speaker_points": [{"evidence_span": {**item, "issue": "UNKNOWN"}}]}]
    elif profile == review.DOCUMENT_PROFILE:
        structure["document_requests"] = [
            {**item, "source_issue": "근거 요청", "source_parent": "예산", "related_topic_ids": []}]
    else:
        structure["uncertain"] = [{**item, "automatic_review": profile == review.VERIFY_PROFILE}]
    source = {"atoms": [{"id": "a", "sequence": 1}]}
    original = deepcopy((brief, source))
    calls = []
    pending = review.review_candidates(
        brief, lambda: calls.append("source") or source, lambda: calls.append("history") or [])
    assert calls == ["source", "history"]
    assert pending == review.review_candidates(brief, source, [])
    assert [r["profile"] for r in pending] == [profile]
    history = [{"status": "READY", "request": {"profile": profile, "atoms": source["atoms"]}}]
    assert not review.review_candidates(brief, lambda: source, lambda: history)
    assert original == (brief, source)


def test_captions_remain_private_across_repeated_speaker_overrides():
    single = {"broadcast_id": "b", "speaker_label": "1", "segment_id": "s", "text": "답변"}
    parts = {"broadcast_id": "b", "segment_id": "p", "source_speaker_segments": [
        {"speaker": "1", "text": "질의"}, {"speaker": "2", "text": "설명"}]}
    raw = [single, parts, single]
    before = deepcopy(raw)
    rows = apply_speaker_overrides(iter(raw), {("b", "1"): "위원장"})
    assert [r["segment_id"] for r in rows] == ["s", "p:0", "p:1", "s"]
    assert [r["speaker_overridden"] for r in rows] == [True, True, False, True]
    rows[0]["text"] = "다른 내용"
    assert rows[-1]["text"] == "답변"
    assert all(not r["speaker_overridden"] for r in apply_speaker_overrides(raw, {}))
    assert raw == before



def test_scan_uses_only_relevant_history():
    import os
    from uuid import uuid4
    import psycopg
    from psycopg.types.json import Jsonb
    from app.db.topic_structure_repository import TopicStructureRepository
    from app.services.ontology_semantic import PROFILE, BATCH_START

    dsn = os.environ.get("WATCH_TEST_DATABASE_URL", "")
    if not dsn.startswith("postgresql://postgres@/watch_trial?host="):
        pytest.skip("requires the isolated watch test runner")
    sid = uuid4()
    with psycopg.connect(dsn) as db:
        db.execute("""CREATE TEMP TABLE meeting_topic_structure_batches (
                      structure_id uuid, batch_index integer, attempt integer, status text,
                      error_code text, request_snapshot jsonb, created_at timestamptz)""")
        for i, (profile, status, age) in enumerate([
            (review.PROFILE, "READY", 8), (review.PROFILE, "FAILED", 1),
            (review.DOCUMENT_PROFILE, "FAILED", 0), (PROFILE, "READY", 1),
            (PROFILE, "FAILED", 0), (PROFILE, "FAILED", 2), ("unrelated", "FAILED", 0),
        ]):
            db.execute("""INSERT INTO meeting_topic_structure_batches VALUES
                       (%s, %s, 1, %s, NULL, %s, now()-make_interval(days=>%s))""",
                       (sid, BATCH_START+i, status, Jsonb({"profile":profile}), age))
        repo = TopicStructureRepository(db)
        rows = repo.review_history(sid, [review.PROFILE, review.DOCUMENT_PROFILE])
        assert [item["index"] for item in rows] == [BATCH_START, BATCH_START+2]
        rows = repo.review_history(sid, [PROFILE], ontology_start=BATCH_START)
        assert [item["index"] for item in rows] == [BATCH_START+4]
        assert not repo.review_history(sid, [PROFILE], ontology_start=BATCH_START+5)
        db.rollback()
