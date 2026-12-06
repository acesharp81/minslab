import asyncio
from types import SimpleNamespace

import pytest

from app import main


def test_prewarm_runs_at_start_and_only_after_new_batch(monkeypatch):
    versions = iter(["batch-1", "batch-1", "batch-2"])
    warmed = []

    class FakeDB:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def scalar(self, query):
            return next(versions)

    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(main, "SessionLocal", FakeDB)
    monkeypatch.setattr(main, "settings", SimpleNamespace(g2b_mode="live"))
    monkeypatch.setattr(main.notices, "current_classification_notice_ids", lambda db: {})
    monkeypatch.setattr(main.reports, "prewarm_statistics", lambda periods: warmed.append(periods))
    monkeypatch.setattr(main.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main._prewarm_operational_views())
    assert len(warmed) == 2
    assert warmed[0] == ("30d", "month", "year", "all")
