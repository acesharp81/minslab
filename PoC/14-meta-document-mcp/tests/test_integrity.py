"""Regression cases S3–S7 with synthetic source documents only."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from hwpx import HwpxDocument
from meta_mcp import (
    evidence,
    expressions,
    forms,
    metadata,
    operations,
    proposals,
    reuse,
    review,
)
from meta_mcp.demo import fixture, kit
from meta_mcp.package import DocumentError, pack, unpack
from meta_mcp.workspace import Workspace
from test_forms import payload
from test_reuse import summary_edit
from test_review import confirm, explicit, manual, pasted, upload


def template(labels, limit=100):
    doc = forms.draft(
        {"text": "\n".join(label + ": {" + label + "}" for label in labels), "purpose": ""}
    )
    doc["rules"]["f1"]["limit"] = limit
    return forms.publish(payload(doc))["hwpx"]


def publish(job):
    return review.generate(job, job["template_id"], job["version"], job["snapshot"]["id"])[0]


def quotes(job, key):
    return [f["quote"] for f in evidence.matches_for(job, key)]


class IntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = review.create("lab", None, template(["총사업비", "사업명"]))
        review.register(
            cls.base, pasted("총사업비: 100000원\n사업명: 모의숲\n지역명은 누리동 분류명은 공원")
        )
        for key in review.field_rules(cls.base):
            confirm(cls.base, key)

    def setUp(self):
        self.job = deepcopy(self.base)

    def derive(self, labels, mapping, limit=100):
        return reuse.derive(self.job, self.job["snapshot"]["id"], template(labels, limit), mapping)

    def test_s3_only_unmapped_fields_use_all_boundaries(self):
        original = self.job
        names = [f"항목{i:02d}" for i in range(1, 26)]
        parent = review.create("lab", None, template(names[:20]))
        for i in range(5):
            lines = [f"{label}: 값{label[2:]}" for label in names[i * 5 : i * 5 + 5]]
            review.register(parent, upload(fixture(lines)))
        for k in review.field_rules(parent):
            confirm(parent, k)
        self.job = parent
        mapping = {f"f{i}": f"f{i}" if i <= 15 else "" for i in range(1, 21)}
        with (
            patch.object(evidence, "parse_upload", side_effect=AssertionError),
            patch.object(review, "read_metadata", wraps=metadata.read_metadata) as extracted,
        ):
            child = self.derive(names[:15] + names[20:], mapping, 80)
        self.assertEqual(extracted.call_count, 5)
        self.assertTrue(
            all(list(c.args[1]) == [f"f{i}" for i in range(16, 21)] for c in extracted.call_args_list)
        )
        self.assertEqual(len(child["origin"]["inputs"]), 15)
        self.assertEqual([child["metrics"][k] for k in ("mapped", "reused", "suggested")], [15, 14, 5])
        self.assertIsNone(child["snapshot"])
        self.assertEqual(child["reviews"]["f1"]["state"], "draft")
        confirm(child, "f1")
        for i in range(16, 21):
            key = f"f{i}"
            self.assertNotIn(key, child["reviews"])
            self.assertEqual(quotes(child, key), [f"값{i + 5}"])
            confirm(child, key)
        self.assertEqual(child["metrics"]["rechecked"], 1)
        self.assertEqual(publish(child), publish(child))
        self.assertEqual(child["metrics"]["model_calls"], 0)
        self.job = original

    def test_s3_partial_label_and_local_context(self):
        source = self.job["sources"][0]
        rows = list(metadata.read_metadata(source, {"f1": metadata.defaults("지역명")}))
        self.assertEqual([f["quote"] for f in rows], ["누리동"])
        child = self.derive(
            ["지역명", "분류명", "사업명", "과정명"], {"f1": "", "f2": "f2", "f3": "f2", "f4": ""}
        )
        self.assertEqual(quotes(child, "f1"), ["누리동"])
        (f,) = evidence.matches_for(child, "f1")
        self.assertEqual(f["range"], [5, 8])
        ids = [s["id"] for s in child["sources"]]
        with self.assertRaises(DocumentError):
            proposals.missing(child, ids)
        with patch.object(proposals.context_model, "field_matches", return_value=[]) as model:
            proposals.find(child, ids)
            self.assertEqual(list(model.call_args.args[0]), ["f4"])

    def test_s4_revision_preserves_same_value_and_removed_citation_is_cleared(self):
        job = self.job
        review.register(job, pasted("총사업비: 120000원\n사업명: 모의숲"))
        self.assertEqual(job["metrics"]["reopened"], 1)
        self.assertEqual(job["reviews"]["f2"]["state"], "confirmed")
        last = evidence.matches_for(job, "f1")[-1]
        confirm(job, "f1", explicit(last, reason="정정 공문"))
        review.remove_source(job, last["source"])
        self.assertIsNone(job["snapshot"])
        self.assertEqual(job["reviews"]["f1"]["value"], "")
        self.assertEqual(job["reviews"]["f2"]["state"], "confirmed")

    def test_s3_no_shared_field_still_requires_human_review(self):
        child = self.derive(["지역명"], {"f1": ""})
        self.assertEqual(child["origin"]["inputs"], {})
        self.assertEqual(quotes(child, "f1"), ["누리동"])
        self.assertIsNone(child["snapshot"])

    def test_s5_two_amounts_and_explicit_years(self):
        rules = {"f1": metadata.defaults("총사업비"), "f2": metadata.defaults("2026년 사업비")}
        src = evidence.collect(
            pasted(
                "총사업비를 100,000원에서 120,000원으로 변경한다.\n2027년 사업비: 20000원\n2026년 사업비: 18000원"
            ),
            "lab",
        )
        self.assertEqual(
            [f["quote"] for f in metadata.read_metadata(src, rules)],
            ["100,000원", "120,000원", "18000원"],
        )

    def test_s4_historical_web_download_only_after_explicit_choice(self):
        with tempfile.TemporaryDirectory() as path:
            store = Workspace(Path(path))
            parent = store.insert(self.job)
            ref = {"job_id": self.job["job_id"], "revision": 1}
            child = store.execute(
                "reuse",
                {
                    **ref,
                    "snapshot_id": self.job["snapshot"]["id"],
                    "hwpx": self.job["hwpx"],
                    "mapping": {"f1": "f1", "f2": "f2"},
                },
                parent["token"],
            )
            job, token = child["job"], child["token"]
            self.assertEqual(job["origin_status"], "same")
            query = {k: job[k] for k in ("job_id", "revision", "version", "snapshot_id", "template_id")}
            data = store.execute("generate", query, token)[0]
            auth = store.execute("connect", {"job_id": job["job_id"], "revision": 1}, token)
            query["revision"] += 1
            store.execute(
                "register", {**ref, "source": pasted("총사업비를 정정합니다.")}, parent["token"]
            )

            def state():
                return store.execute("open", {"job_id": job["job_id"]}, token)["job"]["origin_status"]

            self.assertEqual(state(), "changed")
            with self.assertRaisesRegex(DocumentError, "과거본"):
                store.execute("generate", query, token)
            args = {k: v for k, v in query.items() if k != "revision"}
            with self.assertRaisesRegex(DocumentError, "과거본"):
                store.execute(
                    "bridge",
                    {"job_id": job["job_id"], "tool": "document_generate", "arguments": args},
                    auth["grant"],
                )
            self.assertEqual(store.execute("generate", {**query, "historical": True}, token)[0], data)
            store.execute("discard", {**ref, "revision": 2}, parent["token"])
            self.assertEqual(state(), "missing")

    def test_s5_amendments_with_and_without_amount(self):
        for text, expected in [
            ("확정 통보에 따라 전체 사업 금액을 150000원으로 변경한다.", ["150000원"]),
            ("총사업비는 변경 예정이며 별도 통보한다.", []),
            ("사업비 조정으로 기존 공문을 취소합니다.", []),
        ]:
            with self.subTest(text=text):
                job = deepcopy(self.job)
                old = job["snapshot"]["id"]
                review.register(job, pasted(text))
                review.seal(job)
                self.assertIsNone(job["snapshot"])
                self.assertEqual(quotes(job, "f1"), ["100000원", *expected])
                self.assertEqual(evidence.status(job, "f1"), "conflict")
                self.assertEqual(job["reviews"]["f2"]["state"], "confirmed")
                with self.assertRaises(DocumentError):
                    review.generate(job, job["template_id"], 1, old)
                with self.assertRaises(DocumentError):
                    confirm(job, "f1")
                refs = [job["sources"][0]["id"]]
                self.assertEqual(operations.candidates(job, "f1", refs)["status"], "candidate")
                self.assertEqual(operations.candidates(job, "f1", refs)["notices"], [])
                if expected:
                    confirm(
                        job, "f1", explicit(evidence.matches_for(job, "f1")[-1], reason="변경 공문 확인")
                    )
                    self.assertIn("150000원", HwpxDocument.open(publish(job)).paragraphs[0].text)

    def test_s5_money_scopes_in_lines_tables_and_context(self):
        job = self.job
        first = publish(job)
        review.register(
            job, pasted("당해연도 사업비: 18000원\n집행액: 22000원\n2027년 사업비를 32000원으로 변경")
        )
        review.seal(job)
        self.assertEqual(quotes(job, "f1"), ["100000원"])
        self.assertEqual(first, publish(job))
        with self.assertRaisesRegex(DocumentError, "금액 범위"):
            self.derive(["당해연도 사업비"], {"f1": "f1"})
        rules = {
            "f1": metadata.defaults("총사업비"),
            "f2": metadata.defaults("당해연도 사업비"),
            "f3": metadata.defaults("집행액"),
        }
        rules["f1"]["aliases"] = ["사업비"]
        src = evidence.collect(
            pasted("총사업비: 150,000원, 당해연도 사업비: 18000원, 집행액: 13000원"), "lab"
        )
        found = list(metadata.read_metadata(src, rules))
        self.assertEqual(
            [(f["key"], f["quote"]) for f in found],
            [("custom.f1", "150,000원"), ("custom.f2", "18000원"), ("custom.f3", "13000원")],
        )
        blank = review.create("lab", None, job["hwpx"])
        rows = [{"field": "f1", "segment": "1", "quote": "18000원"}]
        self.assertFalse(proposals.fact_candidates(blank, rules, {"1": (src, src["blocks"][0])}, rows))
        doc = HwpxDocument.new()
        table = doc.add_table(2, 2)
        for i, (label, value) in enumerate([("총 사업비", "1억 원"), ("당해연도 사업비", "2만원")]):
            table.cell(i, 0).text = label
            table.cell(i, 1).text = value
        table_src = evidence.collect(upload(doc.to_bytes()), "lab")
        self.assertEqual(
            [r["quote"] for r in metadata.read_metadata(table_src, rules)], ["1억 원", "2만원"]
        )

    def test_s6_generated_file_blocked_before_mutation(self):
        output = publish(self.job)
        original = deepcopy(self.job)
        for blob in (output, pack(unpack(output)), kit()["C-result.hwpx"]):
            for job in (self.job, review.create("lab", 1)):
                with self.assertRaisesRegex(DocumentError, "생성본"):
                    review.register(
                        job, {**upload(blob), "name": "변경한이름.hwpx", "as_of": "2026-12-16"}
                    )
        self.assertEqual(self.job, original)
        self.assertEqual(publish(self.job), output)

    def test_s6_duplicate_rejected_before_worker(self):
        raw = upload(fixture(["사업명: 모의숲"]))
        review.register(self.job, raw)
        with (
            patch("meta_mcp.evidence.subprocess.run", side_effect=AssertionError),
            self.assertRaisesRegex(DocumentError, "같은 기준일"),
        ):
            review.register(self.job, {**raw, "name": "이동.hwpx"})
        review.register(self.job, {**raw, "as_of": "2026-12-16"})
        self.assertEqual(evidence.status(self.job, "f2"), "conflict")

    def test_s7_summary_uses_current_confirmation_and_revalidates(self):
        child = reuse.derive(self.job, self.job["snapshot"]["id"], None, ["f1", "f2"])
        key = child["summary"]["output"]
        k = next(k for k, source in child["origin"]["mapping"].items() if source == "f1")
        active = expressions.current(child, key)
        old = expressions.compose(child, active)
        confirm(child, key, summary_edit(old))
        review.review_field(child, k, manual("101000원"), confirm=False)
        with self.assertRaises(DocumentError):
            expressions.compose(child, active)
        confirm(child, k, manual("101000원"))
        self.assertIsNone(child["snapshot"])
        self.assertEqual(review.view(child)["summary_inputs"]["f1"]["value"], "101000원")
        self.assertEqual(child["origin"]["inputs"]["f1"]["value"], "100000원")
        for text in (old, "변경 후 100,000원", "총액 10만 원"):
            with self.assertRaises(DocumentError):
                confirm(child, key, summary_edit(text))
        current = expressions.compose(child, active)
        self.assertEqual(current, "101000원 · 모의숲")
        confirm(child, key, summary_edit(current))
        facts = operations.candidates(child, key, [s["id"] for s in child["sources"]])["input_facts"]
        self.assertNotIn("100000원", [f["quote"] for f in facts])
        lines = [p.text for p in HwpxDocument.open(publish(child)).paragraphs]
        self.assertEqual(sum("101000원" in line for line in lines), 2)
        child["reviews"][k]["version"] += 1
        with self.assertRaisesRegex(DocumentError, "변경"):
            review.checked_values(child)

    def test_s7_legacy_summary_requires_reconfirmation(self):
        child = reuse.derive(self.job, self.job["snapshot"]["id"], None, ["f1"])
        key = child["summary"]["output"]
        confirm(child, key, summary_edit("100000원"))
        del child["reviews"][key]["input_versions"]
        review.check_summary_version(child)
        self.assertEqual(child["reviews"][key]["state"], "draft")
        self.assertTrue(review.view(child)["summary_outdated"])
        self.assertIsNone(child["snapshot"])
        confirm(child, key, summary_edit("100000원"))
        self.assertIsNotNone(child["snapshot"])
