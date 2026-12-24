import json
import time
from contextlib import nullcontext
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.policy_issue_repository import PolicyIssueRepository, referenced_utterances
from app.services import committee_projections as cp
from app.services.request_timing import RequestTiming, Timings, current


def test_utterances_only_official_topic_keys_and_dedup():
    key = uuid4()
    records = [{"brief": {"topics": [None, {"evidence_ids": [str(uuid4())]},
               {"official_evidence_ids": [str(key), key, None, "stt-002", "x"]}]}}]
    assert referenced_utterances(records) == [key]
    assert not referenced_utterances([])


def test_policy_version_updates_before_expiry(monkeypatch):
    repo = PolicyIssueRepository(None)
    monkeypatch.setattr(PolicyIssueRepository, "_cache_value", None)
    monkeypatch.setattr(PolicyIssueRepository, "_cache_version", None)
    monkeypatch.setattr(PolicyIssueRepository, "_cache_expires_at", 0.0)
    with patch.object(repo, "_source_version", side_effect=[(1,), (1,), (2,)]), \
         patch.object(repo, "_build_specific_issue_flow", side_effect=[{"v":1},{"v":2}]) as build:
        assert [repo.specific_issue_flow()["v"] for _ in range(3)] == [1,1,2]
        assert build.call_count == 2


def _snapshot(key):
    return cp.Snapshot(key, {"a":"doc"}, {"a":[["TOPIC","주제",1]]},
                       {name:{"items":[]} for name in ("", *cp.TARGET_COMMITTEES)}, time.time())


def test_public_projection_persists_and_stale_or_invalid_file_is_rejected(tmp_path):
    path = tmp_path / "snapshot"
    expected = _snapshot("one")
    cp.save_snapshot(path, expected)
    assert cp.read_snapshot(path, "one") == expected
    assert not path.stat().st_mode & 0o077
    assert cp.read_snapshot(path, "two") is None
    with patch.object(cp, "time", return_value=expected.built + 21600):
        assert cp.read_snapshot(path, "one") is None
    path.write_bytes(b"{")
    assert cp.read_snapshot(path, "one") is None


def test_version_change_and_failed_refresh_are_atomic(tmp_path, monkeypatch):
    service = cp.CommitteeProjections()
    path = tmp_path / "snapshot"
    version = MagicMock(side_effect=[("one", []), ("one", []), ("two", []), ("two", [])])
    monkeypatch.setattr(cp, "fingerprint", version)
    monkeypatch.setattr(cp, "connect", lambda dsn: nullcontext(MagicMock()))
    build = MagicMock(side_effect=[_snapshot("one"), ValueError("bad input"), _snapshot("two")])
    monkeypatch.setattr(cp, "build", build)
    for _ in range(2):
        service.refresh("offline", path)
    assert build.call_count == 1
    with pytest.raises(ValueError):
        service.refresh("offline", path)
    assert service.current().version == "one"
    assert cp.read_snapshot(path, "one") is not None
    service.refresh("offline", path)
    assert service.current().version == "two"
    service.checked -= 121
    assert service.current() is None


def test_timing_uses_route_template_without_private_values():
    app = FastAPI()
    metrics = Timings()
    app.add_middleware(RequestTiming, metrics=metrics)

    @app.get("/api/meetings/{identifier}")
    def sample(identifier: str):
        current.get().query += 0.5
        return {"ok": True}

    with patch("app.services.request_timing.emit") as emit:
        client = TestClient(app)
        assert client.get("/api/meetings/private-key?q=search-term").status_code == 200
        assert client.get("/api/unknown-data").status_code == 404
        assert metrics.routes["/api/meetings/{identifier}"]["db_ms"] == 500
        metrics.lag(.4)
        metrics.flush()
        data = str(emit.call_args_list)
        assert all(value not in data for value in ("private-key", "search-term", "unknown-data"))
        assert "api.loop.delay" in data
        assert not metrics.routes
    assert current.get() is None
