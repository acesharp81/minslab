"""No access to Google, the production queue, OpenAI or site credentials."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import admin_auth
import dot_drive as d
import dot_store
import main
from tests.test_dot import SAMPLE

FOLDER = "folder-test-000000000"
ITEM = "file-test-000000000"
TOKEN = "ingress-" + "a" * 40


class DriveTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(d, "ROOT", root / "drive"))
        self.enterContext(patch.object(dot_store, "DB", root / "reports.sqlite3"))
        self.enterContext(patch.dict(os.environ, {"DOT_DRIVE_FOLDER_ID": FOLDER, "DOT_REPORT_TOKEN": TOKEN}))
        self.enterContext(patch.dict(os.environ, {"DOT_DRIVE_AUTO_PUBLISH": "0"}))
        self.enterContext(patch.object(d, "load_project_env"))
        self.db = self.enterContext(d.database())
        self.files = {}
        self.items = []
        self.posted = []
        self.downloads = 0
        self.failure = False
        self.writer = False
        self.shared = True
        self.client = self.enterContext(httpx.Client(transport=httpx.MockTransport(self.serve)))
        self.drive = d.Drive(self.client, "google", FOLDER)

    def add(self, rev=1, **change):
        name = f"nvda-investment-2026-12-24-r{rev}.json"
        raw = json.dumps(
            {**SAMPLE, "status": "draft", "source_revision": rev, **change}, ensure_ascii=False, indent=2
        ).encode()
        item = {
            "id": ITEM + str(len(self.items)),
            "name": name,
            "parents": [FOLDER],
            "mimeType": "application/json",
            "sha256Checksum": hashlib.sha256(raw).hexdigest(),
            "size": str(len(raw)),
            "version": "1",
        }
        self.items.append(item)
        self.files[item["id"]] = raw
        return item

    def serve(self, request):
        if request.url.host == "www.googleapis.com":
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.headers["authorization"], "Bearer google")
            if request.url.path.endswith("/" + FOLDER):
                if not self.shared:
                    return httpx.Response(404)
                return httpx.Response(
                    200,
                    json={
                        "id": FOLDER,
                        "mimeType": "application/vnd.google-apps.folder",
                        "capabilities": {
                            "canEdit": self.writer,
                            "canListChildren": True,
                            "canAddChildren": self.writer,
                        },
                    },
                )
            if request.url.path.endswith("/files"):
                self.assertIn(f"'{FOLDER}' in parents", request.url.params["q"])
                if not request.url.params.get("pageToken"):
                    return httpx.Response(200, json={"files": [], "nextPageToken": "p2"})
                return httpx.Response(200, json={"files": self.items})
            self.assertEqual(request.url.params["alt"], "media")
            self.downloads += 1
            return httpx.Response(200, content=self.files[request.url.path.split("/")[-1]])
        self.assertEqual(str(request.url), d.INGRESS)
        self.assertEqual(request.headers["authorization"], "Bearer " + TOKEN)
        self.assertEqual(request.method, "POST")
        self.posted.append(request.content)
        if self.failure:
            return httpx.Response(503, json={"request_id": "e" * 32, "error": "storage_unavailable"})
        try:
            data = dot_store.receive(dot_store.Report.model_validate_json(request.content), "b" * 32)
        except dot_store.Failure as exc:
            return httpx.Response(exc.status, json={"error": exc.code, "request_id": "d" * 32})
        return httpx.Response(201 if data["result"] == "created" else 200, json=data)

    def poll(self):
        d.process(self.db, self.drive, self.client, TOKEN)

    def test_revision_order_private_idempotence_and_conflict(self):
        self.add(2, title="정정")
        self.add()
        self.poll()
        self.poll()
        self.assertEqual(len(self.posted), 2)
        self.add()
        self.add(2, title="별도 내용")
        self.poll()
        jobs = d.status()["jobs"]
        self.assertEqual(
            {x["result"] for x in jobs}, {"created", "duplicate", "corrected", "revision_conflict"}
        )
        self.assertEqual(len({x["report_id"] for x in jobs if x["status"] == "done"}), 1)
        self.assertTrue(all(x["sha256"] and x["request_id"] for x in jobs))
        self.assertEqual(dot_store.listing(dot_store.Filters())["total"], 0)
        self.assertTrue(all("payload" not in x for x in jobs))
        self.assertFalse(
            self.db.execute("SELECT 1 FROM jobs WHERE payload IS NOT NULL AND status='done'").fetchone()
        )

    def test_drive_publication_is_scoped_and_does_not_reopen_hidden_reports(self):
        os.environ["DOT_DRIVE_AUTO_PUBLISH"] = "1"
        self.add()
        self.add(report_key="test-dots-validation")
        self.add(report_key="example-nvda-2026-12-24")
        self.add(report_key="private-report", title="[비공개] 수신 시험")
        self.add(
            report_key="image",
            image={"url": "https://example.org/img", "rights": "check", "alt": "img", "source_id": "S1"},
        )
        self.poll()
        rows = dot_store.listing(dot_store.Filters())
        self.assertEqual(rows["total"], 1)
        rid = rows["items"][0]["id"]
        self.add(2, title="정정")
        self.poll()
        self.assertEqual(dot_store.detail(rid)["title"], "정정")
        self.assertFalse(dot_store.publish_drive_version(rid, 1, "b" * 32))
        current = dot_store.detail(rid, True)
        dot_store.update(rid, dot_store.Action(action="hide", expected=current["lock_version"]), "hide")
        self.add(2, title="정정")
        self.add(3, title="비공개 후 정정")
        self.poll()
        self.assertEqual(dot_store.listing(dot_store.Filters())["total"], 0)

    def test_direct_api_and_editorial_changes_stay_drafts(self):
        os.environ["DOT_DRIVE_AUTO_PUBLISH"] = "1"
        report = dot_store.Report.model_validate(SAMPLE)
        rid = dot_store.receive(report, "direct")["id"]
        self.assertFalse(dot_store.publish_drive_version(rid, 1, "wrong-receipt"))
        self.assertEqual(dot_store.listing(dot_store.Filters())["total"], 0)
        dot_store.update(rid, dot_store.Action(action="edit", expected=1, change=report), "edit")
        self.add()
        self.poll()
        self.assertEqual(dot_store.listing(dot_store.Filters())["total"], 0)

    def test_durable_retry_uses_original_bytes_even_after_file_changes(self):
        item = self.add()
        self.failure = True
        self.poll()
        self.assertEqual(d.status()["counts"], {"retry": 1})
        self.files[item["id"]] = b"changed"
        self.failure = False
        self.poll()
        self.assertEqual(len(self.posted), 1)
        d.configure({"retry": 1})
        self.poll()
        self.assertEqual(len(self.posted), 2)
        self.assertEqual(self.posted[0], self.posted[1])
        self.assertEqual(self.downloads, 1)
        self.assertEqual(d.status()["counts"], {"done": 1})

    def test_untrusted_objects_and_malformed_payloads(self):
        self.add()["parents"] = ["other"]
        self.add()["mimeType"] = "application/vnd.google-apps.shortcut"
        self.add()["trashed"] = True
        self.add()["name"] = "nvda-investment-2026-12-20-r1.json"
        self.add(status="published")
        self.add()["size"] = str(d.MAX_BYTES + 1)
        self.add()["sha256Checksum"] = "0" * 64
        self.add()["name"] = "bad.json"
        self.add(sources=[])
        self.poll()
        self.assertEqual(self.posted, [])
        self.assertEqual(
            {x["result"] for x in d.status()["jobs"]},
            {
                "filename_mismatch",
                "draft_required",
                "body_too_large",
                "file_changed",
                "filename_invalid",
                "invalid_report",
            },
        )
        for raw in (b'{"status":"draft","status":"draft"}', b"not-json"):
            with self.assertRaises(d.Problem):
                d.validate("ai-news-2000-01-01-r1.json", raw)

    def test_waiting_for_original(self):
        self.add(2)
        self.poll()
        self.assertEqual(self.posted, [])
        self.assertEqual(d.status()["jobs"][0]["result"], "waiting_for_original")
        self.add()
        self.poll()
        d.configure({"retry": 1})
        self.poll()
        self.assertEqual(d.status()["counts"], {"done": 2})

    def test_setup_private_key_not_exposed_and_account_is_reader(self):
        self.assertEqual(d.run(), "waiting")
        d.init_key()
        script = d.status()["setup"]["script"]
        self.assertIn("BEGIN CERTIFICATE", script)
        self.assertNotIn("PRIVATE", script)
        self.assertNotIn(TOKEN, script)
        with self.assertRaises(FileExistsError):
            d.init_key()
        self.drive.verify()
        self.writer = True
        with self.assertRaisesRegex(d.Problem, "reader_only"):
            self.drive.verify()
        with self.assertRaisesRegex(d.Problem, "invalid_project"):
            d.configure({"project": "user@gmail.com"})
        self.assertIsNone(d.status()["project"])

    def test_authenticated_scan(self):
        self.add()
        d.init_key()
        with (
            patch.object(d, "access_token", return_value="google"),
            patch.object(d.httpx, "Client") as new_client,
        ):
            new_client.return_value.__enter__.return_value = self.client
            self.assertTrue(d.configure({"project": "sample-project-123"})["confirmed"])
            self.assertEqual(d.run(), "ok")
        self.assertEqual(d.status()["counts"], {"done": 1})
        self.assertEqual(d.status()["found"], 1)

    def test_wait_for_viewer_then_collect_without_second_registration(self):
        self.add()
        d.init_key()
        self.shared = False
        with (
            patch.object(d, "access_token", return_value="google"),
            patch.object(d.httpx, "Client") as new_client,
        ):
            new_client.return_value.__enter__.return_value = self.client
            result = d.configure({"project": "sample-project-123"})
            self.assertFalse(result["confirmed"])
            self.assertEqual(d.status()["account"], result["account"])
            self.assertEqual(d.run(), "waiting")
            self.assertEqual(d.status()["status"], "awaiting_share")
            self.assertFalse(self.posted)
            self.shared = True
            self.assertEqual(d.run(), "ok")
            self.assertEqual(len(self.posted), 1)
            self.shared = False
            with self.assertRaisesRegex(d.Problem, "awaiting_share"):
                d.configure({"project": "another-project-123"})
            self.assertEqual(d.status()["project"], "sample-project-123")


class AdminDriveTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_and_same_origin_required(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(d, "ROOT", root / "drive"))
        self.enterContext(patch.dict(os.environ, {"DOT_DRIVE_FOLDER_ID": FOLDER, "DOT_REPORT_TOKEN": TOKEN}))
        auth = admin_auth.AdminAuth(password="test", secret="session-test")
        self.enterContext(patch.object(main, "ADMIN_AUTH", auth))
        url = "/api/admin/dot/drive"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="https://testserver"
        ) as client:
            self.assertEqual((await client.get(url)).status_code, 401)
            self.assertEqual((await client.get(url + "/qr.svg")).status_code, 401)
            self.assertEqual((await client.post(url, json={})).status_code, 401)
            client.cookies.set(admin_auth.SESSION_COOKIE, auth.issue_session())
            self.assertEqual((await client.post(url, json={})).status_code, 403)
            self.assertEqual(
                (
                    await client.post(url, json={"project": "bad!"}, headers={"x-dot-request": "1"})
                ).status_code,
                422,
            )
            info = await client.get(url)
            self.assertEqual(info.status_code, 200)
            self.assertNotIn(TOKEN, info.text)
            self.assertIn("no-store", info.headers["cache-control"])
            self.assertEqual(info.json()["folder_url"], "https://drive.google.com/drive/folders/" + FOLDER)
            qr = await client.get(url + "/qr.svg")
            self.assertEqual(qr.status_code, 200)
            self.assertIn("image/svg+xml", qr.headers["content-type"])
            self.assertIn("no-store", qr.headers["cache-control"])
            self.assertTrue(qr.content.startswith(b"<svg"))
