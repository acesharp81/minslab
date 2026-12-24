"""Model responses and credentials are simulated. No test uses an external provider."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from meta_mcp import assistance, reuse, review
from meta_mcp.package import DocumentError
from meta_mcp.workspace import Workspace
from test_review import confirm, manual, pasted, spec

ADMIN = {"nonce": "test-session"}
TEMPLATE = {
    "task": "template",
    "model": "gpt-5.4-mini",
    "approval": None,
    "options": {"example": "training", "indexes": [0]},
}


def accept(request, ticket):
    return {**request, "approval": {"test_only": True, "consent": True, "ticket": ticket}}


class TestApprovals(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Workspace(Path(tmp.name))
        patcher = patch("meta_mcp.assistance.complete")
        self.model = patcher.start()
        self.addCleanup(patcher.stop)

    def test_permission_is_single_use_scoped_and_time_limited(self):
        def submit(args, admin=ADMIN):
            return assistance.run(self.store, admin, args)

        for request, admin in [
            (TEMPLATE, None),
            ({**TEMPLATE, "options": {"text": "시험"}}, ADMIN),
            ({**TEMPLATE, "model": "other"}, ADMIN),
        ]:
            with self.assertRaises(DocumentError):
                submit(request, admin)
        preview = submit(TEMPLATE)
        self.assertEqual(
            json.loads(preview["preview"])["segments"], {"1": "‘생활 속 과학’ 과정을 개설합니다."}
        )
        send = accept(TEMPLATE, preview["ticket"])
        for changes in [
            {"model": "gpt-5.4"},
            {"options": {"example": "training", "indexes": [1]}},
            {"approval": {**send["approval"], "test_only": 1}},
            {"approval": {**send["approval"], "consent": False}},
        ]:
            with self.assertRaises(DocumentError):
                submit({**send, **changes})
        with self.assertRaises(DocumentError):
            submit(send, {"nonce": "other"})
        self.model.assert_not_called()
        row = {
            "segment": "1",
            "quote": "생활 속 과학",
            "label": "과정명",
            "kind": "text",
            "limit": 100,
            "required": True,
            "instruction": "공식 명칭",
        }
        self.model.return_value = {"rows": [row, {**row, "quote": "근거 없음"}]}
        response = submit(send)
        self.assertEqual(response["suggestions"][0]["range"], [1, 8])
        self.assertEqual(response["discarded"], 1)
        self.assertEqual(self.model.call_args.args[0]["input"], preview["preview"])
        with self.assertRaises(DocumentError):
            submit(send)
        with patch("meta_mcp.assistance.time.time", return_value=1):
            old = submit(TEMPLATE)["ticket"]
        with self.assertRaises(DocumentError):
            submit(accept(TEMPLATE, old))
        self.model.assert_called_once()

    def test_mixed_upload_and_unapproved_values_never_reach_provider(self):
        job = review.create("lab", 1)
        review.register(job, spec("prose"))
        chosen = {"source_ids": [job["sources"][0]["id"]]}
        review.register(job, pasted("임의로 입력한 가상 문장"))
        with self.assertRaises(DocumentError):
            assistance.prepare("missing", chosen, job)
        job["sources"].pop()
        job["sources"][0]["blocks"][0]["text"] = "등록 예제와 다른 내용"
        with self.assertRaises(DocumentError):
            assistance.prepare("missing", chosen, job)
        parent = review.create("lab", 1)
        review.register(parent, spec())
        for key in ("name", "date", "place"):
            confirm(parent, key, manual("가상회의센터") if key == "place" else None)
        child = reuse.derive(parent, parent["snapshot"]["id"], None, ["name", "place"])
        with self.assertRaises(DocumentError):
            assistance.prepare("summary", {}, child)
        child = reuse.derive(parent, parent["snapshot"]["id"], None, ["name"])
        key = next(k for k, src in child["origin"]["mapping"].items() if src == "name")
        confirm(child, key, manual("직접 보완한 합성 행사명"))
        with self.assertRaises(DocumentError):
            assistance.prepare("summary", {}, child)
        self.model.assert_not_called()

    def test_missing_quote_and_summary_preserve_drafts(self):
        job = review.create("lab", 1)
        review.register(job, spec("prose"))
        initial = self.store.insert(job)

        def invoke(data, token):
            return self.store.execute("assist", data, token, admin=ADMIN)

        params = {
            **TEMPLATE,
            "task": "missing",
            "options": {"source_ids": [job["sources"][0]["id"]]},
            "job_id": job["job_id"],
            "revision": 1,
        }
        with self.assertRaises(DocumentError):
            invoke(params, "x" * 43)
        preview = invoke(params, initial["token"])
        self.assertNotIn(job["job_id"], preview["preview"])
        self.assertNotIn("lab", json.dumps(list(json.loads(preview["preview"])["segments"].values())))
        self.model.return_value = {
            "rows": [
                {"field": "1", "segment": "2", "quote": "가상연수원 2회의실"},
                {"field": "1", "segment": "2", "quote": "없는 회의실"},
            ]
        }
        result = invoke(accept(params, preview["ticket"]), initial["token"])
        facts = [f for f in result["job"]["facts"] if f["method"] == "model"]
        self.assertEqual([f["quote"] for f in facts], ["가상연수원 2회의실"])
        self.assertEqual(result["job"]["reviews"], {})
        with self.assertRaises(DocumentError):
            invoke(params, initial["token"])

        parent = review.create("lab", 1)
        review.register(parent, spec())
        for key in ("name", "date", "place"):
            confirm(parent, key)
        child = reuse.derive(parent, parent["snapshot"]["id"], None, ["name", "place"])
        summary = self.store.insert(child)
        params = {**TEMPLATE, "task": "summary", "options": {}, "job_id": child["job_id"], "revision": 1}
        preview = invoke(params, summary["token"])
        self.assertEqual(set(json.loads(preview["preview"])), {"limit", "values"})
        self.assertNotIn("2027. 4. 9.", preview["preview"])
        self.model.return_value = {"summary": "2027년 정책실험 워크숍을 가상연수원 2회의실에서 개최"}
        result = invoke(accept(params, preview["ticket"]), summary["token"])
        self.assertEqual(result["proposal"], self.model.return_value["summary"])
        self.assertEqual(result["job"]["reviews"], child["reviews"])
        params["revision"] = 2
        preview = invoke(params, summary["token"])
        self.model.return_value = {"summary": "7,000명 참석"}
        blocked = invoke(accept(params, preview["ticket"]), summary["token"])
        self.assertTrue(blocked["failed"])
        self.assertNotIn("proposal", blocked)
        self.assertEqual(blocked["job"]["reviews"], child["reviews"])
