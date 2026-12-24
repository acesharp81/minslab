import unittest
from unittest.mock import Mock
from datetime import datetime, timezone, timedelta
from app.ingestion.executive_caption_worker import recess_window


class RecessTests(unittest.TestCase):
    def test_only_confirmed_pause_covers_whole_window(self):
        db = Mock()
        end = datetime.now(timezone.utc)
        start = end - timedelta(seconds=60)
        def status(seconds, age, closing=False):
            db.execute.return_value.fetchone.return_value = (
                None if seconds is None else (end + timedelta(seconds=seconds),))
            return recess_window(db, 1, start, end, end+timedelta(seconds=age), closing)
        self.assertEqual(status(None, 5), "KEEP")
        self.assertEqual(status(-5, 10), "WAIT")
        self.assertEqual(status(-5, 10, True), "KEEP")
        self.assertEqual(status(-5, 46), "KEEP")
        self.assertEqual(status(1, 12), "PAUSE")
        self.assertEqual(status(1, 80), "KEEP")
