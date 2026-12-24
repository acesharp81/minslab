import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from test_guarded_watch import guard

path = Path(__file__).resolve().parents[2] / "scripts" / "backup_window.py"
spec = importlib.util.spec_from_file_location("backup_window", path)
window = importlib.util.module_from_spec(spec)
spec.loader.exec_module(window)


class ArchiveTests(TestCase):
    def test_threshold_resources_and_missing_baseline(self):
        ready = window.permitted
        self.assertFalse(ready(None, 200000, 8500000, 1, 4))
        self.assertFalse(ready(1, 36*3600, 8500000, 1, 4))
        self.assertTrue(ready(1, 36*3600+1, 8500000, 1, 4))
        self.assertFalse(ready(1, 40*3600, 1024, 1, 4))
        self.assertFalse(ready(1, 40*3600, 8500000, 3.5, 4))

    def test_only_published_complete_archives(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            first = root/"daily-20261221T172126Z"
            first.mkdir()
            self.assertIsNone(window.latest_success(root))
            for f in window.FILES:
                (first/f).write_text("fixture")
            stamp = window.latest_success(root)
            self.assertIsNotNone(stamp)
            (root/"daily-20261222T172126Z").symlink_to(first)
            self.assertEqual(window.latest_success(root), stamp)

    def test_active_archive_cannot_trigger_cutover(self):
        def system(unit, prop):
            if unit == guard.SERVICE:
                return "failed" if prop == "ActiveState" else "75"
            return "active"
        with mock.patch.object(guard,"system",side_effect=system), \
             mock.patch.object(guard,"store"),mock.patch.object(guard,"stage") as stage, \
             mock.patch.object(guard,"database",side_effect=[(1,0,21),(1,0,0),(1,0,1),(1,0,0)]), \
             mock.patch.object(guard,"run",side_effect=["wait","ready",""]) as run, \
             mock.patch.object(guard.time,"time",return_value=1798012277), \
             mock.patch.object(guard.Path,"glob",return_value=[]):
            state={"phase":"waiting"}
            for _ in range(4):
                guard.tick({"source":"unused"},state)
            self.assertEqual(run.call_count,3)
            self.assertEqual(run.call_args.args,("systemctl","start","--no-block",guard.SERVICE))
            stage.assert_not_called()
            self.assertEqual(state["phase"],"waiting")
