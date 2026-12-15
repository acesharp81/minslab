"""C06–C08. No user files, external calls or production data directories."""

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from hwpx import HwpxDocument
from meta_mcp import review, web
from meta_mcp.advice import advise
from meta_mcp.budget import Gateway, Settings
from meta_mcp.demo import kit
from meta_mcp.evidence import matches_for, status
from meta_mcp.package import DocumentError
from meta_mcp.workspace import Workspace


def spec(sample="base", day="2026-12-15"):
    return {"sample": sample, "project_id": "lab", "as_of": day}


def upload(data):
    return {
        "project_id": "lab",
        "as_of": "2026-12-15",
        "name": "B.hwpx",
        "hwpx": base64.b64encode(data).decode(),
    }


def pasted(text):
    return {"project_id": "lab", "as_of": "2026-12-15", "name": "보완", "text": text}


def explicit(fact, **changes):
    return {"fact_id": fact["id"], "value": fact["quote"], "evidence": "", "reason": "", **changes}


def manual(value):
    return {
        "fact_id": None,
        "value": value,
        "evidence": "보충 회의록 1쪽",
        "reason": "담당자가 원문 대조",
    }


def confirm(job, key, fields=None):
    if fields is None:
        fields = explicit(matches_for(job, key)[0])
    review.review_field(job, key, fields, confirm=True)
    review.seal(job)


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.job = review.create("lab", 1)

    def test_c06_upload_exact_quotes_reopen(self):
        job = self.job
        review.register(job, upload(kit()["B-source.hwpx"]))
        self.assertEqual(len(job["facts"]), 3)
        self.assertNotIn("hwpx", job["sources"][0])
        for f in job["facts"]:
            s = job["sources"][0]
            self.assertEqual((f["project_id"], f["as_of"], f["source"]), ("lab", "2026-12-15", s["id"]))
            line = next(p["text"] for p in s["blocks"] if p["block"] == f["block"])
            self.assertEqual(line[slice(*f["range"])], f["quote"])
            confirm(job, f["key"].split(".")[1])
        with patch("socket.socket.connect", side_effect=AssertionError("network")):
            for _ in range(2):
                result, report = review.generate(job, "event", 1, job["snapshot"]["id"])
                self.assertEqual(result, kit()["C-result.hwpx"])
                self.assertEqual(report["model_calls"], 0)
        self.assertEqual(job["metrics"]["downloads"], 2)
        job["sources"][0]["blocks"][0]["text"] = "다른 문장"
        with self.assertRaises(DocumentError) as err:
            review.generate(job, "event", 1, job["snapshot"]["id"])
        self.assertEqual(err.exception.code, "AMBIGUOUS_BINDING")

    def test_c06_file_boundaries(self):
        for invalid in (
            upload(kit()["A-template.hwpx"]),
            upload(b"bad"),
            upload(b"a" * 1048577),
            pasted("{이름}"),
            pasted(""),
            spec(day="2026-13-03"),
            {**spec(), "project_id": "other"},
            {**spec(), "path": "input.hwpx"},
        ):
            with self.assertRaises(DocumentError):
                review.register(self.job, invalid)
        self.assertFalse(self.job["sources"])
        self.assertFalse(self.job["facts"])

    def test_c06_cells_offsets_unicode(self):
        doc = HwpxDocument.new()
        doc.paragraphs[0].add_run("😀 행사명은 2027년 주민간담회이다.")
        doc.add_table(1, 1).cell(0, 0).text = "○ (일시/장소) 2027. 2. 8. / 가상회관 1회의실"
        review.register(self.job, upload(doc.to_bytes()))
        name, day, place = self.job["facts"]
        self.assertEqual(name["range"][0], 7)
        self.assertIn("/t0/r0/c0/p0", day["block"])
        self.assertEqual(
            (name["quote"], day["quote"], place["quote"]),
            ("2027년 주민간담회", "2027. 2. 8.", "가상회관 1회의실"),
        )

    def test_c06_adjacent_cell_evidence_and_date_boundaries(self):
        doc = HwpxDocument.new()
        table = doc.add_table(2, 2)
        table.cell(0, 0).text = "행사명"
        table.cell(0, 1).text = "  2027년 마을 회의"
        table.cell(1, 0).text = "개최일"
        table.cell(1, 1).text = "2027. 4. 9.(금) ~ 2027. 4. 11.(일)"
        review.register(self.job, upload(doc.to_bytes()))
        name, period = self.job["facts"]
        self.assertIn("/r0/c1/", name["block"])
        self.assertEqual((name["quote"], name["range"][0]), ("2027년 마을 회의", 2))
        self.assertEqual(period["key"], "event.period")
        self.assertEqual(status(self.job, "date"), "missing")
        review.register(self.job, pasted("○ (일시/장소) 2027. 4. 9. / 미정"))
        self.assertEqual(status(self.job, "date"), "candidate")
        self.assertEqual(status(self.job, "place"), "missing")

    def test_c07_course_period_and_online_not_facility(self):
        job = self.job
        review.register(job, spec("course"))
        self.assertEqual([x["key"] for x in job["facts"]], ["event.course", "event.period"])
        self.assertEqual([status(job, k) for k in ("name", "date", "place")], ["missing"] * 3)
        for key, value in [
            ("place", "온라인 및 오프라인 총 8회"),
            ("place", "추후 공지"),
            ("date", "2027. 2. 29."),
            ("date", "2027. 4. 9. ~ 2027. 5. 1."),
        ]:
            with self.assertRaises(DocumentError):
                confirm(job, key, manual(value))
        review.register(job, pasted("일시: 2027-03-01부터 2027-04-01까지"))
        self.assertEqual(status(job, "date"), "missing")

    def test_c07_conflict_and_missing_block(self):
        job = self.job
        review.register(job, spec("missing"))
        review.register(job, spec("changed"))
        self.assertEqual((status(job, "date"), status(job, "place")), ("conflict", "missing"))
        confirm(job, "name")
        different = matches_for(job, "date")[1]
        with self.assertRaises(DocumentError):
            confirm(job, "date", explicit(different))
        confirm(job, "date", explicit(different, reason="변경 공문 우선"))
        with self.assertRaises(DocumentError) as err:
            review.generate(job, "event", 1, "fake")
        self.assertEqual((err.exception.code, err.exception.fields), ("REVIEW_REQUIRED", ["place"]))
        review.register(job, spec("place"))
        confirm(job, "place")
        snap = job["snapshot"]
        self.assertEqual(snap["reviews"]["date"]["reason"], "변경 공문 우선")
        self.assertEqual(snap["reviews"]["date"]["fact_id"], different["id"])
        result, _ = review.generate(job, "event", 1, snap["id"])
        self.assertIn("2027. 4. 16.", HwpxDocument.open(result).paragraphs[-1].text)
        review.remove_source(job, different["source"])
        self.assertIsNone(job["snapshot"])
        self.assertIsNone(job["reviews"]["date"]["fact_id"])
        self.assertEqual(job["reviews"]["place"]["state"], "confirmed")

    def test_c07_same_value_distinct_dates(self):
        job = self.job
        review.register(job, spec())
        for key in ("name", "date", "place"):
            confirm(job, key)
        old = job["snapshot"]["id"]
        review.register(job, spec("place", day="2026-12-16"))
        self.assertEqual(status(job, "place"), "conflict")
        self.assertEqual(job["reviews"]["place"]["state"], "draft")
        self.assertEqual(job["reviews"]["name"]["state"], "confirmed")
        with self.assertRaises(DocumentError):
            review.generate(job, "event", 1, old)
        confirm(job, "place", explicit(matches_for(job, "place")[1], reason="기준일 대조"))
        with self.assertRaises(DocumentError):
            review.generate(job, "event", 1, old)

    def test_c08_manual_length_and_original_fact(self):
        job = self.job
        review.register(job, spec())
        name = matches_for(job, "name")[0]
        for length in (99, 100):
            value = "가 😀" + "나" * (length - 3)
            confirm(job, "name", explicit(name, value=value, reason="출력용 문구"))
            self.assertEqual(len(job["reviews"]["name"]["value"]), length)
            self.assertEqual(name["quote"], "2027년 정책실험 워크숍")
        for edits in [
            manual("가 " + "나" * 99),
            manual("  "),
            {**manual("수정"), "reason": ""},
            {**manual("수정"), "evidence": ""},
            explicit(name, value="교체"),
            explicit(name, confirmed_by="fake"),
            explicit(matches_for(job, "place")[0]),
        ]:
            with self.assertRaises(DocumentError):
                confirm(job, "name", edits)
        confirm(job, "name", manual("새 이름"))
        self.assertEqual(job["reviews"]["name"]["method"], "manual")
        self.assertTrue(job["reviews"]["name"]["confirmed_by"].startswith("session-"))


class SuggestionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.job = review.create("lab", 1)
        review.register(self.job, spec("prose"))
        self.requests = []
        self.failure = False
        self.wrong = False
        client = httpx.Client(transport=httpx.MockTransport(self.reply))
        self.addCleanup(client.close)
        self.gateway = Gateway(Settings("key", "test", "http://meter", Path(folder.name)), client)

    def reply(self, request):
        path = request.url.path
        payload = json.loads(request.content)
        self.requests.append((path, payload))
        if path.endswith("/reserve"):
            return httpx.Response(200, json={"event_id": payload["event_id"], "kind": "shared_http"})
        if path.endswith("/settle"):
            return httpx.Response(200, json={"settled": True})
        if path.endswith("/usage-events"):
            return httpx.Response(200, json={"recorded": True})
        self.assertEqual(path, "/v1/responses")
        self.assertNotIn("입력한 이름", payload["input"])
        self.assertNotIn("lab", payload["input"])
        self.assertEqual(
            payload["text"]["format"]["schema"]["properties"]["facts"]["items"]["properties"]["field"][
                "enum"
            ],
            ["place"],
        )
        if self.failure:
            return httpx.Response(503, json={})
        ref = {
            "field": "place",
            "source": self.job["sources"][0]["id"],
            "block": "s0/p1",
            "quote": "가상연수원 2회의실",
        }
        rows = [
            {**ref, "quote": "없는 시설"},
            {**ref, "source": "another"},
            {**ref, "field": "name"},
            {**ref, "block": "s0/p0"},
        ]
        if not self.wrong:
            rows.append(ref)
        return httpx.Response(
            200,
            json={
                "usage": {"input_tokens": 200, "output_tokens": 32},
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps({"facts": rows})}],
                    }
                ],
            },
        )

    def test_c06_only_grounded_quotes_and_missing_fields(self):
        confirm(self.job, "name", manual("입력한 이름"))
        self.wrong = True
        advise(self.job, gateway=self.gateway)
        self.assertEqual(status(self.job, "place"), "missing")
        self.wrong = False
        advise(self.job, gateway=self.gateway)
        self.assertEqual(len(matches_for(self.job, "place")), 1)
        self.assertEqual(matches_for(self.job, "place")[0]["method"], "model")
        self.assertNotIn("place", self.job["reviews"])
        self.assertEqual(self.job["reviews"]["name"]["value"], "입력한 이름")
        advise(self.job, gateway=self.gateway)
        self.assertEqual(self.job["metrics"]["model_calls"], 2)
        self.assertEqual(len(self.requests), 8)
        reserve = self.requests[0][1]
        self.assertGreater(reserve["input_bound"], 1024)
        self.assertEqual(self.requests[3][1]["workload"], "metadata_extract")
        self.assertEqual(reserve["event_id"], self.requests[2][1]["event_id"])

    def test_c08_failure_manual_and_two_outputs(self):
        self.failure = True
        confirm(self.job, "name")
        confirm(self.job, "date")
        self.assertIn("직접", advise(self.job, gateway=self.gateway))
        self.assertEqual(self.job["metrics"]["model_failures"], 1)
        confirm(self.job, "place", manual("가상연수원 2회의실"))
        for _ in range(2):
            data, _ = review.generate(self.job, "event", 1, self.job["snapshot"]["id"])
            self.assertEqual(data, kit()["C-result.hwpx"])
        self.assertEqual(len(self.requests), 4)

    def test_no_uploads_sent_to_ai(self):
        review.register(self.job, pasted("가상 문서"))
        with self.assertRaises(DocumentError):
            advise(self.job, gateway=self.gateway)
        self.assertFalse(self.requests)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.store = Workspace(self.path)
        result = self.store.create("lab", 1)
        self.token = result["token"]
        self.job = result["job"]

    def act(self, action, **params):
        data = {"job_id": self.job["job_id"], "revision": self.job["revision"], **params}
        response = self.store.execute(action, data, self.token)
        if isinstance(response, dict) and "job" in response:
            self.job = response["job"]
        return response

    def test_resume_version_token_and_expiry(self):
        self.act("register", source=spec())
        self.act("save", field="name", edits=manual("저장된 표현"))
        ref = {"job_id": self.job["job_id"]}
        opened = Workspace(self.path).execute("open", ref, self.token)["job"]
        self.assertEqual(opened["reviews"]["name"]["value"], "저장된 표현")
        other = self.store.create("lab", 1)
        for key in (other["token"], ""):
            with self.assertRaises(DocumentError):
                self.store.execute("open", ref, key)
        with self.assertRaises(DocumentError):
            self.act("register", source=spec("place"), revision=1)
        with patch("time.time", return_value=opened["expires"] + 1):
            with self.assertRaises(DocumentError):
                self.store.execute("open", ref, self.token)
            self.store.expire()
            with self.store.connection() as db:
                self.assertEqual(db.execute("select count(*) from jobs").fetchone()[0], 0)

    def test_generation_only_with_server_snapshot(self):
        self.act("register", source=spec())
        args = {"template_id": "event", "version": 1, "snapshot_id": "fake"}
        for params in (
            args,
            {**args, "confirmed": True},
            {**args, "values": {}},
            {**args, "confirmed_by": "user"},
        ):
            with self.assertRaises(DocumentError):
                self.act("generate", **params)
        for f in self.job["facts"]:
            self.act("confirm", field=f["key"].split(".")[1], edits=explicit(f))
        with self.assertRaises(DocumentError):
            self.act("generate", **args)
        args["snapshot_id"] = self.job["snapshot_id"]
        with self.assertRaises(DocumentError):
            self.act("generate", **{**args, "version": 2})
        for _ in range(2):
            self.assertEqual(self.act("generate", **args)[0], kit()["C-result.hwpx"])
        self.act("discard")
        with self.assertRaises(DocumentError):
            self.act("generate", **args)


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_workflow(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(web, "workspace", Workspace(Path(tmp))):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=web.app), base_url="http://test/api/work/"
            ) as c:
                self.assertFalse((await c.get("catalog")).json()["models"])
                start = (await c.post("create", json={"project_id": "lab", "version": 2})).json()
                body = {"job_id": start["job"]["job_id"], "revision": 1}
                req = {**body, "source": spec("prose")}
                self.assertEqual((await c.post("register", json=req)).status_code, 403)
                c.headers["x-meta-token"] = start["token"]
                res = await c.post("register", json=req)
                self.assertEqual(res.status_code, 200)
                body["revision"] = res.json()["job"]["revision"]
                self.assertEqual(
                    (await c.post("suggest", json={**body, "model": "gpt-5.4"})).status_code, 403
                )
                blocked = await c.post(
                    "generate",
                    json={**body, "template_id": "event", "version": 2, "snapshot_id": "fake"},
                )
                self.assertEqual(blocked.json()["code"], "REVIEW_REQUIRED")
                self.assertNotIn("file_ref", blocked.json())
                self.assertNotIn("content-disposition", blocked.headers)
                self.assertEqual((await c.post("discard", json=body)).status_code, 200)
