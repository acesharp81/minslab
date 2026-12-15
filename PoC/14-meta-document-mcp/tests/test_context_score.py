"""Score exact locations in five synthetic HWPX documents without contacting a provider."""

import re
import unittest
from pathlib import Path

from meta_mcp import forms, proposals
from meta_mcp.demo import fixture


def score():
    raw = Path(__file__).with_name("context_cases.txt").read_text("utf-8")
    answer_total = predicted_total = correct = label_matches = 0
    for sample in raw.strip().split("\n\n"):
        lines = []
        expected = {}
        for i, line in enumerate(sample.splitlines()):
            match = re.search(r"\{([^|]+)\|([^}]+)\}", line)
            if match:
                label, quote = match.groups()
                expected[(f"s0/p{i}", match.start(), match.start() + len(quote))] = label
                line = line.replace(match[0], quote)
            lines.append(line)
        draft = forms.draft({"hwpx": forms.encode(fixture(lines)), "purpose": ""})
        result = proposals.analyze(
            draft, {"sha256": draft["sha256"], "protected": [], "selection": None, "purpose": ""}
        )
        found = {(s["block"], *s["range"]): s["rule"]["label"] for s in result["suggestions"]}
        answer_total += len(expected)
        predicted_total += len(found)
        correct += len(expected.keys() & found.keys())
        label_matches += sum(expected.get(key) == label for key, label in found.items())
    return answer_total, predicted_total, correct, label_matches


class ContextScoreTests(unittest.TestCase):
    def test_c10_exact_locations(self):
        total, proposals_count, correct, labels = score()
        self.assertEqual(total, 50)
        self.assertGreaterEqual(correct / total, 0.70)
        self.assertGreaterEqual(correct / proposals_count, 0.85)
        self.assertGreaterEqual(labels / total, 0.70)
        print(
            f"Synthetic C10: expected={total} proposed={proposals_count} exact={correct} exact_with_label={labels}"
        )
