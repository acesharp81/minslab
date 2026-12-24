import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

import httpx

import main
import supabase_store as history


class HistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "chat_history.json"
        self.enterContext(patch.object(history, "LOCAL_HISTORY_PATH", self.path))
        self.enterContext(patch.object(history, "_base_url", return_value="https://storage.invalid"))
        self.enterContext(patch.object(history, "_api_key", return_value="test"))
        self.remote = self.enterContext(patch.object(history.request, "urlopen"))
        self.remote.side_effect = URLError(socket.gaierror(-2, "Name or service not known"))
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://testserver")
        )
        self.record = {
            "id": "chat-a",
            "client_id": "device-a",
            "model": "test",
            "title": "질문",
            "messages": [{"role": "user", "content": "질문"}],
        }

    async def get(self, client="device-a"):
        response = await self.client.get("/api/history", params={"client_id": client})
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def save(self, **changes):
        return await self.client.post("/api/history", json={**self.record, **changes})

    async def test_dns_outage_round_trip_and_ownership(self):
        self.assertEqual((await self.get())["items"], [])
        response = await self.save()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["storage"], "local")
        self.assertNotIn("Name or service", response.text)
        await self.save(title="수정")
        self.assertEqual((await self.get("device-b"))["items"], [])
        await self.save(client_id="device-b", title="다른 단말")
        items = (await self.get())["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "수정")
        self.assertEqual(items[0]["messages"], self.record["messages"])
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)

    async def test_recovery_keeps_newest_record(self):
        self.remote.side_effect = TimeoutError()
        await self.save(title="최근 로컬 대화")
        self.remote.side_effect = None
        read = self.remote.return_value.__enter__.return_value.read
        for day, expected in (("2020-01-01", "최근 로컬 대화"), ("2100-01-01", "remote")):
            row = dict(self.record, title="remote", updated_at=day + "T00:00:00Z")
            read.return_value = json.dumps([row, dict(row, id="remote-only")]).encode()
            data = await self.get()
            self.assertEqual(data["storage"], "hybrid")
            self.assertEqual(len(data["items"]), 2)
            self.assertEqual(next(x["title"] for x in data["items"] if x["id"] == "chat-a"), expected)
        read.return_value = json.dumps([self.record]).encode()
        self.assertEqual((await self.save()).json()["storage"], "supabase")

    async def test_plain_text_gateway_response(self):
        self.remote.side_effect = None
        self.remote.return_value.__enter__.return_value.read.return_value = b"Internal Server Error"
        self.assertTrue((await self.save()).json()["saved"])
        self.assertEqual(len((await self.get())["items"]), 1)

    async def test_bad_input_and_storage_failure_return_json(self):
        self.assertEqual((await self.client.post("/api/history", json=None)).status_code, 400)
        self.path.write_text("incomplete")
        for response in (await self.save(), await self.client.get("/api/history?client_id=device-a")):
            self.assertEqual(response.status_code, 503)
            self.assertIn("error", response.json())
            self.assertNotIn("incomplete", response.text)
        self.assertEqual(self.path.read_text(), "incomplete")

    async def test_failed_replace_preserves_original_file(self):
        await self.save()
        original = self.path.read_bytes()
        with patch.object(history.os, "replace", side_effect=OSError("disk failure")):
            response = await self.save(title="수정")
            self.assertEqual(response.status_code, 503)
            self.assertFalse(response.json()["saved"])
        self.assertEqual(self.path.read_bytes(), original)
