"""Run without production secrets, database, gateway or OpenAI calls."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from meta_mcp import web
from meta_mcp.budget import (
    DEFAULT_MODEL,
    LATEST_MODEL,
    MODELS,
    BudgetError,
    Gateway,
    Settings,
    settings,
)
from meta_mcp.sample import SAMPLE, sample_metadata, usage_cost


class ModelTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = Settings("test-key", "meter-test", "http://gateway", self.root)
        self.history = []
        self.fail = {}
        client = httpx.Client(transport=httpx.MockTransport(self.respond))
        self.addCleanup(client.close)
        self.gateway = Gateway(self.config, client)

    def respond(self, request):
        path = request.url.path
        body = json.loads(request.content or b"{}")
        self.history.append((path, body))
        if request.url.host == "gateway":
            self.assertEqual(request.headers["x-minslab-meter-token"], "meter-test")
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn(SAMPLE, str(body))
        else:
            self.assertEqual(request.url.host, "api.openai.com")
            self.assertEqual(request.headers["authorization"], "Bearer test-key")
            self.assertNotIn("x-minslab-meter-token", request.headers)
            self.assertEqual(body["input"], SAMPLE)
            self.assertFalse(body["store"])
        if path in self.fail:
            return httpx.Response(self.fail[path], json={"error": "private diagnostic"})
        if path == "/internal/budget/reserve":
            return httpx.Response(200, json={"kind": "shared_http", "event_id": body["event_id"]})
        if path == "/internal/budget/settle":
            return httpx.Response(200, json={"settled": True})
        if path == "/internal/usage-events":
            return httpx.Response(201, json={"recorded": True})
        if path == "/v1/responses":
            result = {"title": "도서관", "summary": "야간 연장", "keywords": ["수요일"]}
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "usage": {"input_tokens": 100, "output_tokens": 50},
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": json.dumps(result)}],
                        }
                    ],
                },
            )
        raise AssertionError(path)

    def test_each_model_uses_one_reservation(self):
        for model in MODELS:
            self.history.clear()
            self.assertEqual(sample_metadata(model, self.gateway)["title"], "도서관")
            self.assertEqual(
                [path for path, _ in self.history],
                [
                    "/internal/budget/reserve",
                    "/v1/responses",
                    "/internal/budget/settle",
                    "/internal/usage-events",
                ],
            )
            reserve, request, settle, record = [body for _, body in self.history]
            self.assertEqual(reserve["project"], "poc14")
            self.assertEqual(request["model"], reserve["model"])
            self.assertEqual(request["max_output_tokens"], reserve["output_bound"])
            self.assertEqual(settle["input_tokens"], 100)
            self.assertEqual(reserve["event_id"], settle["event_id"])
            self.assertEqual(settle["event_id"], record["event_id"])
            self.assertEqual(record["status"], "COMPLETED")
        self.assertAlmostEqual(record["cost_usd"], 0.0028)

    def test_shared_limits_do_not_fall_back(self):
        with self.assertRaises(ValueError):
            sample_metadata("unreviewed", self.gateway)
        self.assertFalse(self.history)
        for code in (403, 409, 503):
            self.fail["/internal/budget/reserve"] = code
            with self.assertRaises(BudgetError):
                sample_metadata(DEFAULT_MODEL, self.gateway)
        self.assertTrue(all(path.endswith("/reserve") for path, _ in self.history))

    def test_rejected_and_unknown(self):
        for code, rejected, cost in [(429, True, 0), (502, False, None)]:
            self.fail["/v1/responses"] = code
            with self.assertRaises(RuntimeError) as error:
                sample_metadata(LATEST_MODEL, self.gateway)
            self.assertNotIn("private diagnostic", str(error.exception))
            settle = self.history[-2][1]
            self.assertEqual((settle["rejected"], settle["cost_usd"]), (rejected, cost))

    def test_retry_accounting_only(self):
        self.fail["/internal/budget/settle"] = 503
        with self.assertRaises(BudgetError):
            sample_metadata(LATEST_MODEL, self.gateway)
        event_id = self.history[0][1]["event_id"]
        self.fail.clear()
        self.gateway.flush()
        self.gateway.flush()
        self.assertEqual(self.history[-1][1]["event_id"], event_id)
        self.assertEqual(sum(p == "/v1/responses" for p, _ in self.history), 1)
        self.assertEqual(sum(p == "/internal/usage-events" for p, _ in self.history), 1)

    def test_cache_pricing(self):
        cost = usage_cost(
            LATEST_MODEL,
            {
                "input_tokens": 100,
                "output_tokens": 10,
                "input_tokens_details": {
                    "cached_tokens": 40,
                    "cache_write_tokens": 30,
                    "cache_write_tokens_details": {"ttl_12h_tokens": 10},
                },
            },
        )
        self.assertAlmostEqual(cost, (30 * 8 + 40 * 0.4 + 20 * 10 + 10 * 20 + 10 * 40) / 1_000_000)

    @patch.dict(os.environ, {}, clear=True)
    def test_config_is_independent(self):
        project = self.root / "PoC" / "14-sample"
        project.mkdir(parents=True)
        (self.root / ".env").write_text("OpenAI_API_KEY=root-key\nUSAGE_METER_TOKEN=shared\n")
        self.assertEqual(settings(project).key, "root-key")
        self.assertEqual(settings(project).token, "shared")
        (project / ".env").write_text("OPENAI_API_KEY=local-test\n")
        self.assertEqual(settings(project).key, "local-test")
        os.environ["OpenAI_API_KEY"] = "process-key"
        self.assertEqual(settings(project).key, "process-key")
        self.assertNotIn("process-key", repr(settings(project)))


class WebsiteTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_website(self):
        config = Settings("", "", "http://unused")
        with patch.object(web, "settings", return_value=config), patch.object(web, "_expires", 0):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=web.app), base_url="http://test"
            ) as client:
                self.assertIn("메타문서MCP", (await client.get("/")).text)
                data = (await client.get("/api/models")).json()
                self.assertEqual([m["id"] for m in data["models"]], list(MODELS))
                self.assertTrue(all(m["remaining"] is None for m in data["models"]))
                self.assertEqual((await client.post("/api/models")).status_code, 405)
                self.assertEqual((await client.get("/.env")).status_code, 404)
