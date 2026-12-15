"""C12–C15. Synthetic source snapshots, separate workspaces and actual stdio clients."""

import base64
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from hwpx import HwpxDocument
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from meta_mcp import forms, operations, reuse, review, web
from meta_mcp.connection import REF_FIELDS
from meta_mcp.package import DocumentError, unpack
from meta_mcp.workspace import Workspace
from test_forms import payload
from test_review import confirm, explicit, manual, spec


def summary_edit(value):
    return {"fact_id": None, "value": value, "reason": "", "evidence": ""}


def completed():
    parent = review.create("lab", 1)
    review.register(parent, spec("missing"))
    review.register(parent, spec("place", "2026-12-14"))
    for k in review.field_rules(parent):
        confirm(parent, k)
    return parent


def brief(parent):
    return reuse.derive(parent, parent["snapshot"]["id"], None, ["name", "date", "place"])


class ReuseTests(unittest.TestCase):
    def test_c12_no_extraction_independent_snapshot_and_lineage(self):
        parent = completed()
        with (
            patch.object(review, "register", side_effect=AssertionError),
            patch.object(review, "extract", side_effect=AssertionError),
            patch.object(review, "read_metadata", side_effect=AssertionError),
        ):
            child = brief(parent)
        key = child["summary"]["output"]
        self.assertIsNone(child["snapshot"])
        self.assertEqual(child["metrics"]["reused"], 3)
        self.assertEqual(child["origin"]["snapshot_id"], parent["snapshot"]["id"])
        self.assertEqual(child["expires"], parent["expires"])
        self.assertEqual(child["sources"], parent["sources"])
        self.assertEqual(
            {f["id"]: f["as_of"] for f in child["facts"]}, {f["id"]: f["as_of"] for f in parent["facts"]}
        )
        with self.assertRaises(DocumentError):
            review.generate(child, child["template_id"], 1, parent["snapshot"]["id"])
        confirm(child, key, summary_edit("확정 사항 요약"))
        data, report = review.generate(child, child["template_id"], 1, child["snapshot"]["id"])
        self.assertEqual(report["binding_count"], 4)
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(HwpxDocument.open(data).paragraphs[1].text, "확정 사항 요약")
        self.assertEqual(parent["template_id"], "event")
        self.assertNotIn("summary", parent)
        # A later edit in the original must never silently replace a frozen input.
        confirm(parent, "place", manual("다른 회의실"))
        self.assertNotEqual(
            child["origin"]["inputs"]["place"]["value"], parent["reviews"]["place"]["value"]
        )
        self.assertEqual(
            review.generate(child, child["template_id"], 1, child["snapshot"]["id"])[0], data
        )

    def test_c12_recheck_new_constraints_and_manual_evidence(self):
        parent = completed()
        confirm(parent, "place", manual("별도 회의실"))
        draft = forms.draft({"text": "자료명 {자료명}\n장소 {장소}\n{정리}", "purpose": ""})
        draft["rules"]["f1"]["limit"] = 4
        draft["rules"]["f3"]["limit"] = 70
        hwpx = forms.publish(payload(draft))["hwpx"]
        mapping = {"f1": "name", "f2": "place", "f3": "@summary"}
        child = reuse.derive(parent, parent["snapshot"]["id"], hwpx, mapping)
        self.assertEqual(child["reviews"]["f1"]["state"], "draft")
        self.assertEqual(child["reviews"]["f2"]["evidence"], "보충 회의록 1쪽")
        self.assertEqual(child["summary"]["versions"][0]["limit"], 70)
        with self.assertRaises(DocumentError):
            confirm(child, "f1", explicit(child["facts"][0]))
        with self.assertRaises(DocumentError):
            reuse.change_rule(child, inputs=["name"], limit=80, value="요약")
        for bad in [{**mapping, "f1": "other"}, {**mapping, "f1": "@summary"}, {}]:
            with self.assertRaises(DocumentError):
                reuse.derive(parent, parent["snapshot"]["id"], hwpx, bad)

    def test_c12_brief_preserves_date_validation_and_reopens_summary(self):
        child = brief(completed())
        date = next(k for k, v in child["origin"]["mapping"].items() if v == "date")
        output = child["summary"]["output"]
        confirm(child, output, summary_edit("회의 일정"))
        with self.assertRaises(DocumentError):
            confirm(child, date, manual("날짜 형식 오류"))
        confirm(child, date, manual("2027. 4. 12."))
        self.assertEqual(child["reviews"][output]["state"], "draft")
        self.assertIsNone(child["snapshot"])
        self.assertEqual(child["origin"]["inputs"]["date"]["value"], "2027. 4. 9.")

    def test_c13_summary_facts_follow_requested_sources(self):
        child = brief(completed())
        source = child["sources"][0]["id"]
        args = {
            "job_id": child["job_id"],
            "source_refs": [source],
            "field_ids": [child["summary"]["output"]],
        }
        operations.check(child, "metadata_extract", args)
        first = operations.query(child, "metadata_extract", args)["fields"][0]
        self.assertEqual(first["status"], "missing")
        self.assertEqual({f["source"] for f in first["input_facts"]}, {source})
        args["source_refs"].append(child["sources"][1]["id"])
        both = operations.query(child, "metadata_extract", args)["fields"][0]
        self.assertEqual((both["status"], len(both["input_facts"])), ("candidate", 3))

    def test_c13_limits_and_restore_keep_only_facts_confirmed(self):
        child = brief(completed())
        key = child["summary"]["output"]
        value = "가 😀" + "나" * 87
        confirm(child, key, summary_edit(value))
        snapshot = child["snapshot"]["id"]
        reuse.change_rule(child, inputs=["name", "date", "place"], limit=80, value=value)
        self.assertIsNone(child["snapshot"])
        self.assertEqual(sum(item["state"] == "confirmed" for item in child["reviews"].values()), 3)
        self.assertEqual(child["reviews"][key]["value"], value)
        with self.assertRaisesRegex(DocumentError, "80자"):
            confirm(child, key, summary_edit(value))
        reuse.change_rule(child, restore=True, version=1, value=value)
        confirm(child, key, summary_edit(value))
        self.assertNotEqual(child["snapshot"]["id"], snapshot)
        self.assertEqual(child["reviews"][key]["expression_version"], 1)
        self.assertEqual(len(child["summary"]["versions"]), 2)
        with self.assertRaises(DocumentError):
            review.generate(child, child["template_id"], 1, snapshot)
        child["summary"]["active"] = 2
        with self.assertRaises(DocumentError):
            review.generate(child, child["template_id"], 1, child["snapshot"]["id"])

    def test_c13_no_summary_without_proof(self):
        parent = completed()
        with patch.object(reuse.expressions, "compose", side_effect=AssertionError):
            for snap, mapping in [("wrong", ["date"]), (parent["snapshot"]["id"], [])]:
                with self.assertRaises(DocumentError):
                    reuse.derive(parent, snap, None, mapping)
        child = brief(parent)
        for inputs in ([], ["unknown"], ["date", "date"], [False], None):
            with self.assertRaises(DocumentError):
                reuse.change_rule(child, limit=80, inputs=inputs, value=None)
        self.assertEqual(len(child["summary"]["versions"]), 1)
        child["sources"][0]["as_of"] = "2027-02-01"
        with self.assertRaises(DocumentError):
            confirm(child, "f1", summary_edit("불일치"))
        self.assertEqual(child["metrics"]["model_calls"], 0)


class Integration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("meta_mcp", "examples"):
            shutil.copytree(
                Path(__file__).resolve().parents[1] / name,
                self.root / name,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        self.store = Workspace(self.root / "data" / "review")
        self.config = self.root / "connection.json"
        self.params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "meta_mcp.server"],
            cwd=self.root,
            env={"METADOC_CONNECTION_FILE": str(self.config)},
        )

    def issue(self, job):
        record = self.store.insert(job)
        result = self.store.execute("connect", {"job_id": job["job_id"], "revision": 1}, record["token"])
        j = result["job"]
        args = {k: j[k] or "" for k in REF_FIELDS}
        self.config.write_text(json.dumps({**args, "target": "local", "grant": result["grant"]}))
        return args, record["token"], result["grant"]

    async def test_c14_table_styles_mcp_and_revoke(self):
        doc = HwpxDocument.new()
        doc.paragraphs[0].add_run("{행사명}", bold=True, size=17)
        table = doc.add_table(1, 2)
        table.cell(0, 0).text = "고정"
        table.cell(0, 1).text = "{행사명}"
        hwpx = forms.publish(
            payload(forms.draft({"hwpx": forms.encode(doc.to_bytes()), "purpose": ""}))
        )["hwpx"]
        job = review.create("lab", None, hwpx)
        review.register(job, spec())
        confirm(job, "f1")
        args, token, grant = self.issue(job)
        with patch.object(web, "workspace", self.store):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=web.app), base_url="http://test/api/work/"
            ) as client:
                response = await client.post(
                    "generate", json={**args, "revision": 2}, headers={"X-Meta-Token": token}
                )
                self.assertEqual(response.status_code, 200)
        async with stdio_client(self.params) as streams, ClientSession(*streams) as client:
            init = await client.initialize()
            self.assertNotIn(grant, init.instructions)
            self.assertNotIn(token, init.instructions)
            self.assertIn(args["snapshot_id"], init.instructions)
            listing = await client.call_tool(
                "template_get", {k: args[k] for k in ("template_id", "version")}
            )
            self.assertEqual(listing.structuredContent["fields"][0]["bindings"], 2)
            checked = await client.call_tool("metadata_validate", args)
            self.assertEqual(checked.structuredContent["violations"], [])
            generated = await client.call_tool("document_generate", args)
            result = generated.structuredContent
            self.assertEqual(
                (result["binding_count"], result["model_calls"], result["unresolved"]), (2, 0, [])
            )
            self.assertNotIn("hwpx", result)
            resource = await client.read_resource(result["file_ref"])
            self.assertEqual(
                unpack(base64.b64decode(resource.contents[0].blob)), unpack(response.content)
            )
            self.store.execute("revoke", {"job_id": args["job_id"], "revision": 2}, token)
            with self.assertRaises(McpError):
                await client.read_resource(result["file_ref"])

    async def test_c15_http_and_stdio_deny_forged_stale_and_other_jobs(self):
        job = completed()
        args, token, grant = self.issue(job)
        other = completed()
        self.store.insert(other)
        bad = [
            ({"job_id": other["job_id"]}, "ACCESS_DENIED"),
            ({"snapshot_id": other["snapshot"]["id"]}, "ACCESS_DENIED"),
            ({"version": 2}, "VERSION_MISMATCH"),
            ({"version": True}, "VERSION_MISMATCH"),
            ({"confirmed": True}, "INVALID_VALUE"),
            ({"confirmed_by": "user"}, "INVALID_VALUE"),
            ({"values": {}}, "INVALID_VALUE"),
        ]
        async with stdio_client(self.params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            for change, code in bad:
                res = await client.call_tool("document_generate", {**args, **change})
                self.assertTrue(res.isError)
                self.assertDenied(res.structuredContent, code)
        with patch.object(web, "workspace", self.store):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=web.app), base_url="http://test/api/work/"
            ) as client:
                for change, code in bad:
                    res = await client.post(
                        "generate",
                        json={**args, "revision": 2, **change},
                        headers={"X-Meta-Token": token},
                    )
                    self.assertFalse(res.is_success)
                    self.assertNotIn("content-disposition", res.headers)
                    self.assertDenied(res.json(), code)
                ref = {"job_id": args["job_id"]}
                for action, params in [
                    ("open", ref),
                    ("discard", {**ref, "revision": 2}),
                    ("generate", {**args, "revision": 2}),
                ]:
                    self.assertEqual(
                        (
                            await client.post(action, json=params, headers={"X-Meta-Token": grant})
                        ).status_code,
                        403,
                    )
                bridge = {**ref, "tool": "metadata_validate", "arguments": args}
                res = await client.post("bridge", json=bridge, headers={"X-Meta-Token": grant})
                self.assertTrue(res.json()["ok"])
                self.store.execute(
                    "save", {**ref, "revision": 2, "field": "name", "edits": manual("다른 제목")}, token
                )
                res = await client.post("bridge", json=bridge, headers={"X-Meta-Token": grant})
                self.assertDenied(res.json(), "ACCESS_DENIED")

    def assertDenied(self, data, code):
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], code)
        for forbidden in ("file_ref", "hwpx", "정책실험", "가상연수원", "quote", "source_refs"):
            self.assertNotIn(forbidden, str(data))

    async def test_c15_scoped_candidates_missing_conflict_and_unreviewed(self):
        job = review.create("lab", 1)
        review.register(job, spec("missing"))
        review.register(job, spec("changed"))
        args, _, _ = self.issue(job)
        async with stdio_client(self.params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            query = {
                "job_id": job["job_id"],
                "source_refs": [s["id"] for s in job["sources"]],
                "field_ids": ["date", "place"],
            }
            all_rows = (await client.call_tool("metadata_extract", query)).structuredContent["fields"]
            self.assertEqual([r["status"] for r in all_rows], ["conflict", "missing"])
            self.assertEqual(len(all_rows[0]["candidates"]), 2)
            query["source_refs"].pop()
            limited = (await client.call_tool("metadata_extract", query)).structuredContent["fields"]
            self.assertEqual(limited[0]["status"], "candidate")
            self.assertEqual(limited[0]["candidates"][0]["quote"], "2027. 4. 9.")
            for change in ({"field_ids": ["no"]}, {"source_refs": ["other"]}):
                self.assertDenied(
                    (await client.call_tool("metadata_extract", {**query, **change})).structuredContent,
                    "ACCESS_DENIED",
                )
            for tool in ("metadata_validate", "document_generate"):
                data = (await client.call_tool(tool, args)).structuredContent
                self.assertDenied(data, "REVIEW_REQUIRED")
                self.assertIn("place", data["fields"])
                if tool == "metadata_validate":
                    self.assertEqual(data["violations"][0]["fields"], data["fields"])
