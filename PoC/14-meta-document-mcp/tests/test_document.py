"""Synthetic C00-C05 and early C11 checks. No production files or external services."""

import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from hwpx import HwpxDocument
from lxml import etree as ET
from meta_mcp.cli import main
from meta_mcp.demo import example, fixture, kit, verification_zip
from meta_mcp.document import check_selection, inspect_template, render
from meta_mcp.package import (
    HP,
    PREVIEW_IMAGE,
    PREVIEW_TEXT,
    DocumentError,
    blank_preview,
    pack,
    serialize,
    unpack,
    xml,
)
from meta_mcp.web import app

SECTION = "Contents/section0.xml"
PLAN = Path(__file__).resolve().parents[1] / "plan"
EXPECTED = [
    "2027년 정책실험 워크숍 개최계획",
    "○ (명칭) 2027년 정책실험 워크숍",
    "○ (일시/장소) 2027. 4. 9. / 가상연수원 2회의실",
]


def change(data, edit):
    parts = unpack(data)
    root = xml(parts[SECTION])
    edit(root)
    parts[SECTION] = serialize(root)
    return pack(parts)


def fill(source, values, **kwargs):
    return render(source, values, inspect_template(source)["sha256"], **kwargs)[0]


def texts(data):
    return [b["text"] for b in inspect_template(data)["blocks"]]


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.source, self.info = example()
        self.values = self.info["values"]

    def test_c00_contract_positions_and_references(self):
        contracts = (PLAN / "CONTRACTS.md").read_text(encoding="utf-8")
        fence = chr(96) * 3
        template, job, *_ = [
            json.loads(m) for m in re.findall(fence + "json(.*?)" + fence, contracts, re.DOTALL)
        ]
        self.assertEqual(len(self.info["fields"]), 3)
        self.assertEqual(len(self.info["bindings"]), 4)
        for m, expected in zip(self.info["bindings"], template["bindings"], strict=True):
            for key in ("expect", "block", "range"):
                self.assertEqual(m[key], expected[key])
        evidence = texts(kit()["B-source.hwpx"])
        for fact in job["facts"]:
            self.assertIn(fact["quote"], evidence[int(fact["block"].split("/p")[1])])

    def test_c01_reopen_and_match_answer(self):
        with patch("socket.socket.connect", side_effect=AssertionError("network")):
            result, report = render(self.source, self.values, self.info["sha256"])
        self.assertEqual(texts(result), EXPECTED)
        self.assertEqual([p.text for p in HwpxDocument.open(result).paragraphs], EXPECTED)
        self.assertEqual(report["unresolved"], [])
        self.assertEqual(
            (report["model_calls"], report["field_count"], report["binding_count"]), (0, 3, 4)
        )
        self.assertFalse(report["hancom_verified"])
        scanned = inspect_template(self.source)
        self.assertEqual(scanned, {k: self.info[k] for k in scanned})
        self.assertEqual(result, kit()["C-result.hwpx"])

    def test_c02_control_tails_duplicate_ids_and_two_sections(self):
        def put_spaces(root):
            for p in root.findall(HP + "p"):
                p.set("id", "55")
            node = root.findall(HP + "p")[-1].find(f"./{HP}run/{HP}t")
            node.text = "○ (일시/장소) {행사일시}"
            ET.SubElement(node, HP + "fwSpace").tail = "/"
            ET.SubElement(node, HP + "fwSpace").tail = "{행사장소}"

        data = change(self.source, put_spaces)
        result = fill(data, self.values)
        self.assertEqual(texts(result), EXPECTED[:2] + [EXPECTED[2].replace(" / ", "\u3000/\u3000")])
        self.assertEqual(len(list(xml(unpack(result)[SECTION]).iter(HP + "fwSpace"))), 2)
        d = HwpxDocument.new()
        d.paragraphs[0].add_run("{내용}")
        d.add_section()
        d.add_paragraph("다음 {내용}", section_index=1)
        result = fill(d.to_bytes(), {"내용": "문단"})
        self.assertEqual(texts(result), ["문단", "다음 문단"])

    def test_c03_runs_cell_unicode_and_fixed_text(self):
        d = HwpxDocument.new()
        p = d.paragraphs[0]
        p.add_run("😀 시작 {항")
        p.add_run("목} 끝", bold=True)
        d.add_table(1, 2).cell(0, 1).text = "셀 {항목} 고정"
        data = d.to_bytes()
        info = inspect_template(data)
        self.assertEqual(info["bindings"][0]["range"], [5, 9])
        self.assertEqual(len(set(info["bindings"][0]["styles"])), 2)
        self.assertIn("/t0/r0/c1/p0", info["bindings"][1]["block"])
        for value in ("짧", "가 & 나 <문서> 😀"):
            result = fill(data, {"항목": value})
            self.assertEqual(texts(result), [f"😀 시작 {value} 끝", f"셀 {value} 고정"])

            def structure(package):
                return [(n.tag, dict(n.attrib)) for n in xml(unpack(package)[SECTION]).iter()]

            self.assertEqual(structure(data), structure(result))
            self.assertIn(value, HwpxDocument.open(result).paragraphs[0].text)
            self.assertEqual(unpack(data)["Contents/header.xml"], unpack(result)["Contents/header.xml"])

    def test_c03_stop_at_control_boundary_and_multiline_cells(self):
        def insert_control(root):
            p = root.findall(HP + "p")[1]
            t = p.find(f"./{HP}run/{HP}t")
            t.text = "명칭 {행"
            ET.SubElement(t, HP + "tab").tail = "사명}"

        d = HwpxDocument.new()
        cell = d.add_table(1, 1).cell(0, 0)
        cell.text = "{이름}"
        cell.add_paragraph("보호")
        for data in (change(self.source, insert_control), d.to_bytes(), fixture(["{잘못", "된위치}"])):
            with self.assertRaises(DocumentError) as error:
                inspect_template(data)
            self.assertEqual(error.exception.code, "AMBIGUOUS_BINDING")

    def test_c03_c11_protected_merged_and_nested_cells(self):
        d = HwpxDocument.new()
        table = d.add_table(2, 2)
        table.cell(0, 0).text = "{이름}"
        simple = d.to_bytes()
        for flag in ("1", "true", "unknown"):
            with self.subTest(protect=flag):
                protected = change(
                    simple, lambda root, value=flag: next(root.iter(HP + "tc")).set("protect", value)
                )
                with self.assertRaises(DocumentError) as error:
                    fill(protected, {"이름": "시험"})
                self.assertEqual(error.exception.code, "AMBIGUOUS_BINDING")
        table.merge_cells(0, 0, 0, 1)
        merged = d.to_bytes()
        self.assertEqual(next(xml(unpack(merged)[SECTION]).iter(HP + "cellSpan")).get("colSpan"), "2")
        d = HwpxDocument.new()
        cell = d.add_table(1, 1).cell(0, 0)
        cell.text = "{이름}"
        cell.add_table(1, 1)
        for data in (merged, d.to_bytes()):
            with self.assertRaises(DocumentError) as error:
                fill(data, {"이름": "시험"})
            self.assertEqual(error.exception.code, "AMBIGUOUS_BINDING")

    def test_c03_structure_change_stops_output(self):
        from meta_mcp.document import Block

        original = Block.replace

        def alter_style(block, binding, value):
            original(block, binding, value)
            block.paragraph.set("styleIDRef", "999")

        with patch.object(Block, "replace", alter_style), self.assertRaises(DocumentError) as error:
            fill(self.source, self.values)
        self.assertEqual(error.exception.code, "OUTPUT_INVALID")

    def test_c03_invalid_packages(self):
        original = unpack(self.source)
        malformed = {**original, SECTION: b"<invalid/>"}
        dtd = {**original, "settings.xml": b"<!DOCTYPE root><root/>"}
        for data in (
            b"not a zip",
            pack(malformed),
            pack(dtd),
            pack({**original, "../bad": b"xx"}),
            pack({k: v for k, v in original.items() if k != SECTION}),
        ):
            with self.assertRaises(DocumentError):
                inspect_template(data)

    def test_c04_no_guessing_or_main_version_switch(self):
        mark = {**self.info["bindings"][1], "sha256": self.info["sha256"]}
        check_selection(self.info, mark)
        for edits in ({"range": [0, 1]}, {"block": "s0/p0"}, {"expect": "이전값"}, {"before": ""}):
            with self.assertRaises(DocumentError) as error:
                fill(self.source, self.values, selection={**mark, **edits})
            self.assertEqual(error.exception.code, "AMBIGUOUS_BINDING")
        new, info = example(2)
        with self.assertRaises(DocumentError) as error:
            render(new, self.values, info["sha256"], selection=mark)
        self.assertEqual(error.exception.code, "VERSION_MISMATCH")

    def test_c05_machine_only(self):
        files = kit()
        self.assertEqual(files["restore.hwpx"], files["original.hwpx"])
        with ZipFile(io.BytesIO(verification_zip())) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(set(archive.namelist()), set(files))
        for name in ("short.hwpx", "long.hwpx", "restore.hwpx"):
            self.assertEqual(len(HwpxDocument.open(files[name]).paragraphs), 3)
            self.assertEqual(inspect_template(files[name])["bindings"], [])

    def test_c11_rebuild_preview_and_block_unchecked_objects(self):
        parts = unpack(self.source)
        parts[PREVIEW_TEXT] = b"OLD_PRIVATE"
        parts[PREVIEW_IMAGE] = b"OLD_PRIVATE"
        before = pack(parts)
        result = unpack(fill(before, self.values, forbidden=["OLD_PRIVATE"]))
        self.assertEqual(result[PREVIEW_TEXT].decode().splitlines(), EXPECTED)
        self.assertEqual(result[PREVIEW_IMAGE], blank_preview())
        self.assertNotIn(b"OLD_PRIVATE", b"".join(result.values()))
        for name in ("BinData/embedded.bin", "Preview/other.jpg", "Scripts/code.js"):
            with self.assertRaises(DocumentError) as error:
                fill(pack({**parts, name: b"old"}), self.values)
            self.assertEqual(error.exception.code, "OUTPUT_INVALID")

    def test_c11_header_and_metadata(self):
        d = HwpxDocument.new()
        d.paragraphs[0].add_run("{대상}")
        d.page.set_header(text="보호 영역")
        data = d.to_bytes()
        result = fill(data, {"대상": "변경"})
        self.assertIn("보호 영역", unpack(result)[SECTION].decode())
        with self.assertRaises(DocumentError):
            fill(data, {"대상": "변경"}, forbidden=["보호 영역"])
        d.page.set_header(text="{대상}")
        with self.assertRaises(DocumentError):
            fill(d.to_bytes(), {"대상": "변경"})

    def test_cli_never_overwrites_or_publishes_invalid_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            new = root / "result.hwpx"
            original = root / "original.hwpx"
            original.write_bytes(self.source)
            user_file = root / "values.json"

            def attempt(out, values):
                user_file.write_text(json.dumps({"values": values, "sha256": self.info["sha256"]}))
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = main(["render", str(original), str(user_file), str(out)])
                result = json.loads(buf.getvalue())
                self.assertEqual(code, int(not result["ok"]))
                return result

            for bad in ("", "  ", "{확인}", "a\nb", "a" * 501, None):
                result = attempt(new, {**self.values, "행사장소": bad})
                self.assertFalse(result["ok"])
                self.assertNotIn("file_ref", result)
                self.assertFalse(new.exists())
            self.assertEqual(attempt(original, self.values)["code"], "OUTPUT_EXISTS")
            self.assertEqual(original.read_bytes(), self.source)
            self.assertTrue(attempt(new, self.values)["ok"])
            self.assertEqual(texts(new.read_bytes()), EXPECTED)


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def test_synthetic_only(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            info = (await client.get("/api/demo")).json()
            request = {k: info[k] for k in ("sha256", "version", "values")}
            resp = await client.post("/api/demo/render", json=request)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(texts(resp.content), EXPECTED)
            self.assertEqual((await client.get("/demo/C-result.hwpx")).content, resp.content)
            for patch_data in (
                {"version": 2},
                {"values": {}},
                {"file_ref": "unknown"},
                {"confirmed": True},
                {"selection": {"range": [0, 4]}},
            ):
                bad = await client.post("/api/demo/render", json={**request, **patch_data})
                self.assertFalse(bad.json()["ok"])
                self.assertNotIn("content-disposition", bad.headers)
            self.assertEqual((await client.post("/api/demo/render", content=b"raw")).status_code, 422)
            self.assertEqual((await client.get("/demo/reviewed.json")).status_code, 404)
