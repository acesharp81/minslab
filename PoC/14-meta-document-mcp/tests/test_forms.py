"""Authoring and grounded extraction with independent, fictional HWPX examples."""

import base64
import copy
import tempfile
import unittest
from pathlib import Path

from hwpx import HwpxDocument
from meta_mcp import forms, review
from meta_mcp.demo import fixture
from meta_mcp.document import inspect_template
from meta_mcp.evidence import matches_for, status
from meta_mcp.metadata import defaults, read_metadata
from meta_mcp.package import (
    HP,
    MANIFEST,
    PREVIEW_IMAGE,
    PREVIEW_TEXT,
    DocumentError,
    blank_preview,
    pack,
    unpack,
    xml,
)
from meta_mcp.workspace import Workspace


def inspect(data):
    return forms.draft({"hwpx": forms.encode(data), "purpose": "사업명과 예산을 검토한다"})


def payload(draft):
    return {
        "hwpx": draft["hwpx"],
        "sha256": draft["sha256"],
        "spans": draft["spans"],
        "forbid": [],
        "spec": {"name": "지원 내역", "version": 1, "rules": draft["rules"]},
    }


def use_suggestions(data):
    draft = inspect(data)
    for s in draft["suggestions"]:
        key = next((k for k, r in draft["rules"].items() if r["label"] == s["rule"]["label"]), None)
        key = key or "f" + str(len(draft["rules"]) + 1)
        draft["rules"][key] = s["rule"]
        draft["spans"].append({"id": key, **{k: s[k] for k in ("block", "expect", "range")}})
    return payload(draft)


def source(text):
    return {"project_id": "신규", "as_of": "2026-12-15", "text": text, "name": "가상 안내문"}


def accept(job, key, chosen=None):
    f = chosen or matches_for(job, key)[0]
    review.review_field(
        job, key, {"value": f["quote"], "fact_id": f["id"], "reason": "", "evidence": ""}, confirm=True
    )
    review.seal(job)


class FormTests(unittest.TestCase):
    def test_c09_plain_text_to_portable_form(self):
        drafted = forms.draft(
            {"text": "{도서명} 안내\n저자 {저자}\n도서명은 {도서명}입니다.", "purpose": "독서 자료"}
        )
        drafted["rules"]["f2"].update(aliases=["지은이"], instruction="필명으로 확인", limit=25)
        data = forms.publish(payload(drafted))
        reopened = inspect(forms.decode(data["hwpx"]))
        self.assertEqual(reopened["rules"], drafted["rules"])
        self.assertEqual(len(reopened["spans"]), 3)
        job = review.create("신규", None, data["hwpx"])
        self.assertNotIn("hwpx", review.view(job))
        review.register(job, source("도서명은 별을 헤는 시간이다. 지은이는 새벽이다."))
        accept(job, "f1")
        accept(job, "f2")
        result, report = review.generate(job, job["template_id"], 1, job["snapshot"]["id"])
        self.assertEqual(report["binding_count"], 3)
        self.assertEqual(report["source_sha256"], data["info"]["sha256"])
        self.assertEqual(
            [p.text for p in HwpxDocument.open(result).paragraphs],
            ["별을 헤는 시간 안내", "저자 새벽", "도서명은 별을 헤는 시간입니다."],
        )
        self.assertNotIn(forms.META_NAME.encode(), unpack(result)[MANIFEST])

    def test_c10_suggestions_unique_exact_locations(self):
        data = fixture(
            ["봄날 미술관 추진 보고", "사업명: 봄날 미술관", "담당부서: 문화과", "예산: 120만 원"]
        )
        draft = inspect(data)
        found = {(s["block"], *s["range"]) for s in draft["suggestions"]}
        self.assertEqual(found, {("s0/p0", 0, 6), ("s0/p1", 5, 11), ("s0/p2", 6, 9), ("s0/p3", 4, 10)})
        self.assertEqual(len(draft["suggestions"]), 4)
        self.assertEqual(draft["spans"], [])
        self.assertEqual(inspect(fixture(["{사업명} 추진 보고", "사업명: {사업명}"]))["suggestions"], [])

    def test_c10_wrong_source_overlap_and_invalid_conditions_fail(self):
        req = use_suggestions(fixture(["사업명: 가상 계획"]))
        span = req["spans"][0]
        bad = [
            {**req, "sha256": "0" * 64},
            {**req, "spans": [span, span]},
            {**req, "spans": [{**span, "range": [0, 2]}]},
            {**req, "spans": [{**span, "block": "s1/p0"}]},
            {**req, "spans": [{**span, "expect": "다른 글자"}]},
        ]
        for data in bad:
            with self.assertRaises(DocumentError):
                forms.publish(data)
        for change in [{"limit": 501}, {"instruction": ""}, {"label": "{이름}"}, {"kind": "other"}]:
            req2 = copy.deepcopy(req)
            req2["spec"]["rules"]["f1"].update(change)
            with self.assertRaises(DocumentError):
                forms.publish(req2)

    def test_c11_protected_remainders_and_objects(self):
        doc = HwpxDocument.new()
        doc.paragraphs[0].add_run("사업명: 과거 사업명")
        doc.page.set_header(text="과거 사업명")
        with self.assertRaises(DocumentError):
            forms.publish(use_suggestions(doc.to_bytes()))
        data = fixture(["가상 자료", "사업명: 이전 사업의 이름"])
        request = use_suggestions(data)
        with self.assertRaises(DocumentError):
            forms.publish({**request, "forbid": ["가상 자료"]})
        parts = unpack(data)
        parts["BinData/photo.png"] = b"private"
        with self.assertRaises(DocumentError):
            forms.publish(use_suggestions(pack(parts)))
        d = HwpxDocument.new()
        tbl = d.add_table(2, 2)
        tbl.merge_cells(0, 0, 0, 1)
        tbl.cell(0, 0).text = "수정 불가 항목"
        draft = inspect(d.to_bytes())
        row = draft["blocks"][0]
        self.assertTrue(row["locked"])
        draft["rules"] = {"f1": defaults("항목")}
        draft["spans"] = [{"id": "f1", "block": row["block"], "range": [0, 2], "expect": "수정"}]
        with self.assertRaises(DocumentError):
            forms.publish(payload(draft))

    def test_c11_ordinary_table_split_runs_and_preview(self):
        doc = HwpxDocument.new()
        doc.paragraphs[0].add_run("신규 ")
        doc.paragraphs[0].add_run("하늘학교", bold=True)
        doc.paragraphs[0].add_run(" 계획")
        table = doc.add_table(1, 2)
        table.cell(0, 0).text = "사업명"
        table.cell(0, 1).text = "신규 하늘학교"
        parts = unpack(doc.to_bytes())
        parts[PREVIEW_TEXT] = parts[PREVIEW_IMAGE] = "신규 하늘학교".encode()
        raw = pack(parts)
        form = forms.publish(use_suggestions(raw))
        self.assertEqual(len(form["info"]["bindings"]), 2)
        self.assertNotEqual(form["info"]["bindings"][1]["range"][1], len("신규 하늘학교"))
        for body in unpack(forms.decode(form["hwpx"])).values():
            self.assertNotIn("신규 하늘학교".encode(), body)
        output = forms.task(
            "generate",
            {
                "values": {"사업명": "축제 & 과학 😀"},
                "hwpx": form["hwpx"],
                "sha256": form["info"]["sha256"],
            },
        )
        result = base64.b64decode(output["hwpx"])
        self.assertEqual(
            [p["text"] for p in inspect_template(result)["blocks"]],
            ["축제 & 과학 😀 계획", "사업명", "축제 & 과학 😀"],
        )

        def structure(data):
            return [
                (n.tag, dict(n.attrib))
                for n in xml(unpack(data)["Contents/section0.xml"]).iter()
                if n.tag in (HP + "tc", HP + "run", HP + "tbl")
            ]

        self.assertEqual(structure(raw), structure(result))
        self.assertEqual(unpack(result)[PREVIEW_IMAGE], blank_preview())
        self.assertNotIn("신규 하늘학교".encode(), unpack(result)[PREVIEW_TEXT])

    def test_optional_blank_and_missing_required(self):
        draft = inspect(fixture(["{제품} 안내", "가격 {단가}", "비고 {비고}"]))
        draft["rules"]["f2"].update(kind="number", limit=8)
        draft["rules"]["f3"]["required"] = False
        published = forms.publish(payload(draft))
        job = review.create("신규", None, published["hwpx"])
        review.register(job, source("제품: 도화지\n단가: 1,000원"))
        blank = {"fact_id": None, "evidence": "", "reason": "", "value": ""}
        with self.assertRaises(DocumentError):
            review.review_field(job, "f1", blank, confirm=True)
        for bad in ("금액", "123456789"):
            with self.assertRaises(DocumentError):
                review.review_field(
                    job,
                    "f2",
                    {**blank, "value": bad, "reason": "테스트", "evidence": "테스트"},
                    confirm=True,
                )
        accept(job, "f1")
        accept(job, "f2")
        review.review_field(job, "f3", blank, confirm=True)
        review.seal(job)
        output, _ = review.generate(job, job["template_id"], job["version"], job["snapshot"]["id"])
        self.assertEqual(HwpxDocument.open(output).paragraphs[-1].text, "비고 ")

    def test_manual_citation_locked_to_source_and_job(self):
        pub = forms.publish(payload(inspect(fixture(["{작품}"]))))
        job = review.create("신규", None, pub["hwpx"])
        review.register(job, source("😀 하늘빛 전시를 연다."))
        ref = {"source": job["sources"][0]["id"], "block": "s0/p0", "range": [2, 5], "expect": "하늘빛"}
        for change in (
            {"range": [3, 6]},
            {"source": "other"},
            {"block": "s0/p1"},
            {"expect": "원문이 아님"},
        ):
            with self.assertRaises(DocumentError):
                review.cite(job, "f1", {**ref, **change})
        self.assertEqual(status(job, "f1"), "missing")
        chosen = review.cite(job, "f1", ref)
        self.assertEqual(review.cite(job, "f1", ref), chosen)
        accept(job, "f1")
        self.assertEqual(job["snapshot"]["reviews"]["f1"]["method"], "selection")
        with self.assertRaises(DocumentError):
            review.generate(job, "event", 1, job["snapshot"]["id"])

    def test_multiple_custom_projects_use_only_their_own_sources(self):
        pub = forms.publish(payload(inspect(fixture(["{사업명}", "{예산}"]))))
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            previous = None
            for name in ("모래성", "나무집"):
                start = ws.execute("custom", {"project_id": "신규", "hwpx": pub["hwpx"]})
                job = start["job"]
                self.assertEqual(job["facts"], [])
                ref = {"job_id": job["job_id"], "revision": 1}
                params = {**ref, "source": source(f"사업명: {name}\n예산: 30만원")}
                result = ws.execute("register", params, start["token"])["job"]
                self.assertEqual([f["quote"] for f in result["facts"]], [name, "30만원"])
                if previous:
                    with self.assertRaises(DocumentError):
                        ws.execute("open", {"job_id": job["job_id"]}, previous)
                previous = start["token"]

    def test_prose_without_field_labels(self):
        lines = [
            "2027년 5월 1일 가상연수원 대회의실에서 ‘도시의 빛’을 개최한다.",
            "주민 230명이 참석하며 총 1,750만 원을 투입한다.",
        ]
        src = {
            "id": "a",
            "project_id": "b",
            "as_of": "2026-12-15",
            "blocks": [{"block": "p" + str(i), "text": s} for i, s in enumerate(lines)],
        }
        rules = {
            "f" + str(i): defaults(name)
            for i, name in enumerate(("행사명", "행사일시", "장소", "인원", "예산"))
        }
        rows = list(read_metadata(src, rules))
        self.assertEqual(
            [r["quote"] for r in rows],
            ["도시의 빛", "2027년 5월 1일", "가상연수원 대회의실", "230명", "1,750만 원"],
        )
        for row in rows:
            self.assertEqual(lines[int(row["block"][1:])][slice(*row["range"])], row["quote"])

    def test_generic_extraction_on_adjacent_cells_and_periods(self):
        rows = [
            {"block": f"s0/p1/t0/r0/c{i}/p0", "text": text}
            for i, text in enumerate(("담당 부서", "가상지원단"))
        ]
        rows.append({"block": "s0/p2", "text": "교육기간: 2027. 4. 9. ~ 2027. 5. 7."})
        src = {"id": "a", "project_id": "b", "as_of": "2026-12-15", "blocks": rows}
        rules = {"f1": defaults("주관부서"), "f2": defaults("교육기간"), "f3": defaults("행사일시")}
        self.assertEqual(
            [(x["key"], x["quote"]) for x in read_metadata(src, rules)],
            [("custom.f1", "가상지원단"), ("custom.f2", "2027. 4. 9. ~ 2027. 5. 7.")],
        )
