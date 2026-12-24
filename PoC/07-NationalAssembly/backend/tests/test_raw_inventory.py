import sys
from datetime import date
from pathlib import Path
import unittest
import tempfile
from unittest.mock import Mock

from scripts.runtime_metrics import weekly, DAY
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'scripts'))
from raw_inventory import measure


class InventoryTests(unittest.TestCase):
    def test_closed_days_only(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'assembly_schedule/2026/12/17'
            path.mkdir(parents=True)
            (path/'day.json').write_bytes(b"abc")
            (path/'skip').symlink_to(path/'day.json')
            (path.parent/'18').mkdir()
            data = measure(Path(root), date(2026,12,18), {}, Mock())
            self.assertEqual(len(data), 8)
            self.assertNotIn('2026/12/18', data)
            self.assertEqual(data['2026/12/17']['assembly_schedule']['logical_bytes'],3)
            self.assertEqual(measure(Path(root),date(2026,12,18),data,Mock()),data)

    def test_week_uses_recent_samples_and_old_keys(self):
        row = dict(disk_free=2**40, alerts=[], connections=3, time=DAY*10, live=2)
        report = weekly([dict(row, time=DAY, live=4),row], DAY*11)
        self.assertEqual(report["peak_live"],2)
        self.assertEqual(report["samples"],1)
