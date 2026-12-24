import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "metrics", Path(__file__).resolve().parents[2] / "scripts/runtime_metrics.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def sample(t=30 * m.DAY):
    return dict(time=t, sessions=100, temp_bytes=999, resets=None, cpu_ticks=1000, cpu_idle=50,
                cpu_iowait=25, verified=0, daily="success", verify="success", backup_count=1,
                backup_time=t-100, daily_timer="active", verify_timer="active", deadlocks=0,
                db_log_bytes=0, disk_free=120 * 1024**3, db_size=25 * 1024**3, monitor_start=t)


class MetricsChecks(unittest.TestCase):
    def test_require_published_set_with_all_three_files(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "daily-20261214T172113Z"
            path.mkdir()
            (path / "SHA256SUMS").write_text("a")
            (path / "postgres.dump.gpg").write_text("a")
            self.assertEqual(m.backup_stats(Path(d))["backup_count"], 0)
            (path / "state.tar.gpg").write_text("a")
            self.assertEqual(m.backup_stats(Path(d)), {"backup_count": 1, "backup_time": 1797268873,
                                                       "backup_bytes": 3})

    def test_rates_and_reset(self):
        prev = sample()
        row = {**prev, "time": prev["time"] + 900, "cpu_ticks": 1100, "cpu_idle": 75,
               "cpu_iowait": 30, "sessions": 130, "temp_bytes": 999 + 15 * 1024**2}
        self.assertEqual(m.rates(row, prev), {"connections_per_min": 2.0, "temp_mib_per_min": 1.0,
                                             "host_cpu_pct": 70.0, "host_iowait_pct": 5.0})
        row["resets"] = "new"
        self.assertNotIn("connections_per_min", m.rates(row, prev))
        self.assertEqual(m.rates(row, row), {})

    def test_local_mode_handles_old_history_and_still_warns_when_stale(self):
        row = sample()
        row["backup_mode"] = "local"
        previous = dict(row, offsite="pending_configuration")
        self.assertEqual(m.alerts(row, previous), [])
        row["backup_time"] = row["time"] - 31 * 3600
        self.assertEqual(m.alerts(row, previous), ["backup_missing_or_stale"])

    def test_failure_low_space_and_disabled_timers(self):
        row = sample()
        self.assertEqual(m.alerts(row, {}), [])
        row.update(backup_time=0, daily="exit-code", verify_timer="inactive",
                   monitor_start=1, disk_free=99 * 1024**3, deadlocks=2, db_log_bytes=1024**3)
        self.assertCountEqual(m.alerts(row, sample()), ["backup_missing_or_stale", "daily_failed",
            "verify_timer_inactive", "restore_overdue", "insufficient_backup_space",
            "new_deadlock", "db_log_maintenance"])

    def test_history_retention_and_last_success_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "samples.json"
            prev = sample(29*m.DAY)
            prev["verified"] = 28*m.DAY
            row = sample()
            m.record(path, row, [sample(10*m.DAY), prev])
            data = m.json.loads(path.read_text())
            self.assertEqual(len(data), 2)
            self.assertEqual(row["verified"], prev["verified"])
            self.assertEqual(row["alerts"], [])
            row["time"] += 7*m.DAY
            self.assertIn("restore_overdue", m.alerts(row, prev))
