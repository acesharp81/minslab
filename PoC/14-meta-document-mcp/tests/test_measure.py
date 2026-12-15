"""Arithmetic only. Timings here are fictional, not measured savings."""

import unittest

from meta_mcp.measure import summarize


def attempt(i, role, minutes, **extra):
    return {
        "attempt_id": str(i),
        "role": role,
        "method": "rules",
        "completed": True,
        "active_seconds": minutes * 60,
        "wait_seconds": 30,
        "quality_pass": True,
        "independent": True,
        "cost_usd": None,
        **extra,
    }


class TrialTests(unittest.TestCase):
    def test_c16_measurement_example(self):
        rows = [attempt(0, "author", 90)] + [attempt(i, "writer", 15) for i in range(1, 11)]
        report = summarize(rows, baseline=(3600, 18000, 0, 10), support=1200, policy=3600)
        self.assertEqual(report["saved_seconds"], 6000)
        self.assertAlmostEqual(report["saving_rate"], 100 / 360)
        self.assertEqual(report["policy_rate"], 0.6)
        self.assertIsNone(report["cost_per_document_usd"])
        self.assertEqual(report["roles"]["writer"]["wait_seconds"], 300)
        self.assertEqual(summarize(rows, baseline=(3600, 18000, 0, 10), policy=9000)["policy_rate"], 1)

    def test_c16_failures_uncertainty_and_duplicates(self):
        rows = [attempt(1, "writer", 1, completed=False, cost_usd=0.03, failures=1)]
        self.assertIsNone(summarize(rows)["cost_per_document_usd"])
        rows.append(attempt(2, "writer", 2, cost_usd=0.07))
        report = summarize(rows)
        self.assertAlmostEqual(report["cost_per_document_usd"], 0.1)
        self.assertIsNone(report["saving_rate"])
        self.assertEqual(report["roles"]["writer"]["independent_rate"], 0.5)
        self.assertEqual(report["roles"]["writer"]["failures"], 1)
        rows.append(attempt(3, "author", 3, independent=None, quality_pass=None))
        self.assertIsNone(summarize(rows)["roles"]["author"]["independent_rate"])
        with self.assertRaises(ValueError):
            summarize(rows, baseline=(0, 0, 0, 1))
        with self.assertRaises(ValueError):
            summarize(rows + rows)
        with self.assertRaises(ValueError):
            summarize([attempt(5, "author", -1)])
