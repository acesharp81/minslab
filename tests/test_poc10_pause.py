import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from poc10_proxy import proxy_home
from portfolio_loader import load_projects


@patch.dict(os.environ, POC10_PAUSED="1")
class HomePauseTests(unittest.IsolatedAsyncioTestCase):
    async def request(self, path, method):
        send, receive = AsyncMock(), AsyncMock()
        with patch("poc10_proxy.httpx.AsyncClient") as client:
            await proxy_home({"path": path, "method": method}, receive, send, "http://home", is_admin=True)
            client.assert_not_called()
            receive.assert_not_called()
        start, body = [call.args[0] for call in send.await_args_list]
        self.assertEqual(dict(start["headers"])[b"cache-control"], b"no-store")
        return start, body["body"]

    async def test_cutoff_and_catalog(self):
        item = next(p for p in load_projects() if p["id"] == "home")
        self.assertEqual(item["lifecycle"], "read-only")
        self.assertIn("2026년 12월 24일", item["summary"])
        for path in ("/poc/home/assets/app.js", "/poc/home/assets/collection-pause.css"):
            start, body = await self.request(path, "GET")
            self.assertEqual(start["status"], 200)
            self.assertIn("collection-notice", body.decode())
            if path.endswith(".js"):
                self.assertIn("2026-12-24", body.decode())
                self.assertIn("현황 보기", body.decode())
            head, empty = await self.request(path, "HEAD")
            self.assertEqual(int(dict(head["headers"])[b"content-length"]), len(body))
            self.assertEqual(empty, b"")

    async def test_original_dashboard_and_reads_reach_home(self):
        client = httpx.AsyncClient
        for path in ("/poc/home", "/poc/home/", "/poc/home/api/project-collection"):
            send = AsyncMock()
            transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"dashboard"))
            with patch("poc10_proxy.httpx.AsyncClient", side_effect=lambda **kw: client(transport=transport, **kw)):
                await proxy_home({"path": path, "method": "GET"}, AsyncMock(), send, "http://home")
            self.assertEqual(send.await_args.args[0]["body"], b"dashboard")

    async def test_block_admin_writes_without_forwarding(self):
        for endpoint in ("admin/refresh", "project-collection/slices/start", "admin/ai-collection/runs"):
            start, body = await self.request("/poc/home/api/" + endpoint, "POST")
            self.assertEqual(start["status"], 503)
            self.assertIn("일시 중단", body.decode())
