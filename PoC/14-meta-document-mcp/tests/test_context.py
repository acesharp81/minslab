"""C10 offline model and review boundaries, including malformed or conflicting spans."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from meta_mcp import forms, proposals, review
from meta_mcp.evidence import matches_for, status
from meta_mcp.metadata import defaults
from meta_mcp.package import DocumentError
from meta_mcp.workspace import Workspace
from test_forms import payload
from test_review import confirm, manual, spec


def prepared():
    draft = forms.draft(
        {
            "text": "‘생활 속 과학’ 과정을 개설합니다.\n신청은 2027년 3월 18일까지 받습니다.\n정원은 40명입니다.\n수강료 25,000원\n평생교육과에서 주관합니다.",
            "purpose": "",
        }
    )
    return draft, {
        "hwpx": draft["hwpx"],
        "sha256": draft["sha256"],
        "protected": [],
        "selection": None,
        "purpose": "담당부서를 먼저 확인",
    }


def portable():
    draft, params = prepared()
    rows = proposals.analyze(draft, params)["suggestions"]
    for i, row in enumerate(rows):
        key = f"f{i}"
        draft["rules"][key] = row["rule"]
        draft["spans"].append({"id": key, **{k: row[k] for k in ("range", "block", "expect")}})
    return forms.publish(payload(draft))["hwpx"]


class ContextTests(unittest.TestCase):
    def test_c10_place_includes_auditorium_but_excludes_particle(self):
        for room in ("강당", "대강당", "소강당", "회의실"):
            place = f"가상문화회관 {room}"
            rows = proposals.context_model.predict({"1": ("s0/p0", 0, f"{place}에서 개최합니다.")})
            self.assertEqual([(r["label"], r["quote"]) for r in rows], [("행사장소", place)])

    def test_c10_purpose_kinds_and_protected_parts(self):
        draft, params = prepared()
        rows = forms.run("context", params)["suggestions"]
        self.assertEqual(rows[0]["rule"]["label"], "담당부서")
        self.assertEqual(
            {v["expect"]: v["rule"]["kind"] for v in rows},
            {
                "평생교육과": "text",
                "생활 속 과학": "text",
                "2027년 3월 18일": "date",
                "40명": "number",
                "25,000원": "number",
            },
        )
        self.assertTrue(all(v["rule"]["instruction"] for v in rows))
        single = draft["blocks"][1]
        selection = {
            "block": single["block"],
            "range": [0, len(single["text"])],
            "expect": single["text"],
        }
        picks = proposals.analyze(draft, {**params, "selection": selection})["suggestions"]
        self.assertEqual([v["expect"] for v in picks], ["2027년 3월 18일"])
        protected = copy.deepcopy(picks)
        protected[0]["rule"]["instruction"] = "내가 확정한 조건"
        rest = proposals.analyze(draft, {**params, "protected": protected})["suggestions"]
        self.assertEqual(len(rest), 4)
        self.assertEqual(protected[0]["rule"]["instruction"], "내가 확정한 조건")
        self.assertFalse(any(r["block"] == single["block"] for r in rest))

    def test_c10_ignore_stale_untrusted_overlap_ambiguous_and_empty(self):
        draft, params = prepared()
        for bad in [
            {"sha256": "wrong"},
            {"protected": [{"block": "absent", "range": [0, 3], "expect": "없는 값"}]},
            {"selection": {"block": "s0/p0", "expect": "오류", "range": [0, 2]}},
        ]:
            with self.assertRaises(DocumentError):
                proposals.analyze(draft, {**params, **bad})
        part = {"1": ("s0/p0", 3, "빨강 교육과정 가상회관 가상회관")}
        good = {"segment": "1", "quote": "빨강 교육과정", **defaults("과정명")}
        self.assertEqual(proposals.template_candidates(part, [good, good])[0]["range"], [3, 10])
        self.assertEqual(len(proposals.template_candidates(part, [good, good])), 1)
        self.assertFalse(proposals.template_candidates(part, [good, {**good, "quote": "빨강"}]))
        self.assertFalse(
            proposals.template_candidates(
                part,
                [
                    {**good, "quote": "가상회관"},
                    {**good, "label": "{"},
                    {**good, "quote": "원문에 없는 문구"},
                    None,
                ],
            )
        )
        blank = forms.draft({"text": "{사업명}", "purpose": ""})
        with (
            patch.object(proposals.context_model, "predict", side_effect=AssertionError),
            self.assertRaises(DocumentError),
        ):
            proposals.analyze(blank, {**params, "sha256": blank["sha256"]})

    def test_c10_offline_training_to_new_document(self):
        job = review.create("lab", None, portable())
        review.register(job, spec("training"))
        self.assertEqual(len(job["facts"]), 0)
        with patch("socket.socket.connect", side_effect=AssertionError("offline")):
            proposals.find(job, [job["sources"][0]["id"]])
        self.assertFalse(job["reviews"])
        self.assertIsNone(job["snapshot"])
        for key in review.field_rules(job):
            row = matches_for(job, key)[0]
            self.assertEqual(row["method"], "context")
            confirm(job, key)
        self.assertEqual(
            review.checked_values(job),
            {
                "과정명": "별과 우주의 이해",
                "접수마감일": "2027년 8월 22일",
                "참여인원": "24명",
                "참가비": "12,000원",
                "담당부서": "문화사업팀",
            },
        )
        self.assertEqual(job["metrics"]["model_calls"], 0)

    def test_c10_draft_untouched_distinct_sources_conflict(self):
        job = review.create("lab", None, portable())
        review.register(job, spec("training"))
        review.register(job, spec("training", "2026-12-14"))
        keys = {r["label"]: k for k, r in review.field_rules(job).items()}
        confirm(job, keys["담당부서"], manual("기획팀"))
        review.review_field(job, keys["과정명"], manual("초안 유지"), confirm=False)
        before = copy.deepcopy(job["reviews"])
        with self.assertRaises(DocumentError):
            proposals.find(job, ["other"])
        proposals.find(job, [s["id"] for s in job["sources"]])
        self.assertEqual(before, job["reviews"])
        self.assertFalse(matches_for(job, keys["과정명"]))
        self.assertEqual(status(job, keys["참가비"]), "conflict")

    def test_c10_no_uploaded_text_to_external_model(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Workspace(Path(folder))
            initial = store.create("lab", 1)
            token = initial["token"]
            ref = {"job_id": initial["job"]["job_id"]}
            store.execute(
                "register",
                {
                    **ref,
                    "revision": 1,
                    "source": {
                        "project_id": "lab",
                        "as_of": "2026-12-16",
                        "name": "시험",
                        "text": "장소 미확정",
                    },
                },
                token,
            )
            with patch("socket.socket.connect", side_effect=AssertionError("no transmission")):
                with self.assertRaises(DocumentError) as exc:
                    store.execute(
                        "suggest", {**ref, "revision": 2, "model": "gpt-5.4"}, token, allow_ai=True
                    )
                self.assertEqual(exc.exception.code, "ACCESS_DENIED")
                with self.assertRaises(DocumentError):
                    store.execute("context", {**ref, "revision": 2, "source_ids": ["other"]}, token)
