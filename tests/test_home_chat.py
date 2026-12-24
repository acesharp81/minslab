import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

import dot_store
import main
import shared_gpt
from admin_auth import SESSION_COOKIE, AdminAuth


class HomeChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.auth = AdminAuth(password="test-password", secret="test-secret")
        self.enterContext(mock.patch.object(main, "ADMIN_AUTH", self.auth))
        self.enterContext(mock.patch.dict(os.environ, {"OPENAI_API_KEY": "", "OpenAI_API_KEY": "test-key"}))
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://testserver")
        self.client = await self.enterAsyncContext(client)
        self.requests = []
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(dot_store, "DB", Path(folder) / "archive.sqlite3"))
        self.enterContext(mock.patch.object(shared_gpt, "DATA", Path(folder)))
        self.payments = []
        self.policy = {
            "version": 2,
            "roles": {
                r: {"model": m, "label": m}
                for r, m in zip(
                    shared_gpt.ORDER,
                    ("gpt-5.4-mini", "gpt-5.4", "gpt-6-luna", "gpt-6.1-terra", "gpt-6.3-astra"),
                )
            },
        }

        def meter(project, path, body=None):
            self.assertEqual(project, "home_chat")
            if path == "/models":
                return self.policy
            self.payments.append(body)
            if path == "/budget/reserve":
                return {
                    "event_id": body["event_id"],
                    "model": self.policy["roles"][body["role"]]["model"],
                    "version": 2,
                    "duplicate": False,
                }
            return {"settled": True}

        self.enterContext(mock.patch.object(shared_gpt, "gateway", side_effect=meter))
        self.events = [
            {"type": "response.created"},
            {"type": "response.output_text.delta", "delta": "안녕"},
            {"type": "response.output_text.delta", "delta": "하세요"},
            {"type": "response.completed", "response": {"usage": {"input_tokens": 23, "output_tokens": 3}}},
        ]

        def upstream(request):
            self.requests.append(request)
            data = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in self.events)
            return httpx.Response(200, text=data, headers={"content-type": "text/event-stream"})

        original_client = httpx.AsyncClient
        self.enterContext(
            mock.patch.object(
                main.home_chat.httpx,
                "AsyncClient",
                side_effect=lambda **kw: original_client(transport=httpx.MockTransport(upstream), **kw),
            )
        )

    async def login(self):
        response = await self.client.post("/api/admin/login", json={"password": "test-password"})
        self.assertEqual(response.status_code, 200)

    async def chat(self, model, **extra):
        return await self.client.post(
            "/api/home-chat",
            json={
                "model": model,
                "messages": [{"role": "user", "content": "안녕"}],
                **extra,
            },
        )

    async def test_quota_api_public_projection_and_cache(self):
        path = "/api/shared/gpt/quotas"
        self.policy["roles"]["daily_mini"]["label"] = "GPT-5.5 mini"
        self.policy["roles"]["light_luna"]["model"] = "gpt-6.4-luna"
        budget = {
            "status": "AVAILABLE",
            "unit": "tokens",
            "remaining": 0,
            "expires_at": "2100-01-01T00:00:00Z",
        }
        policy = {
            **self.policy,
            "calls": ["private"],
            "history": ["private"],
            "budgets": {
                "mini": budget,
                "main": {**budget, "remaining": 213},
                "credit": {**budget, "unit": "USD", "remaining": 2.125},
            },
        }
        with (
            mock.patch.object(shared_gpt, "_quota_cache", None),
            mock.patch.object(shared_gpt, "gateway", return_value=policy) as gate,
        ):
            response = await self.client.get(path)
            items = response.json()["items"]
            self.assertNotIn("private", response.text)
            self.assertEqual([i["label"] for i in items], ["GPT 5.5 mini", "gpt-5.4", "GPT 6.x"])
            self.assertEqual([i["remaining"] for i in items], [0, 213, 2.125])
            self.assertEqual(items[0]["resets_at"], "2100-01-01T09:00:00+09:00")
            await self.client.get(path)
            self.assertEqual(gate.call_count, 1)
            budget["status"] = "UNAVAILABLE"
            shared_gpt._invalidate_quotas()
            self.assertIsNone((await self.client.get(path)).json()["items"][0]["remaining"])
            shared_gpt._invalidate_quotas()
            gate.side_effect = shared_gpt.Unavailable()
            self.assertEqual((await self.client.get(path)).status_code, 503)

    async def test_menu_follows_signed_admin_session(self):
        for logged_in in (False, True, False):
            if logged_in:
                await self.login()
            else:
                await self.client.post("/api/admin/logout")
            response = await self.client.get("/api/home-chat/models")
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertEqual(response.headers["vary"], "Cookie")
            data = response.json()
            self.assertEqual(data["default"], "gpt-5.4-mini")
            self.assertEqual(bool(data["expires_at"]), logged_in)
            self.assertEqual(
                [(m["name"], m["label"], m["disabled"]) for m in data["models"]],
                [
                    ("gpt-5.4-mini", "gpt-5.4-mini", False),
                    ("gpt-5.4", "gpt-5.4", False),
                    *[
                        (m, prefix + m + ("" if logged_in else " (로그인 필요)"), not logged_in)
                        for m, prefix in (
                            ("gpt-6-luna", "경량 · "),
                            ("gpt-6.1-terra", "경량 · "),
                            ("gpt-6.3-astra", "일반 · "),
                        )
                    ],
                ],
            )
        self.assertEqual(self.requests, [])

    async def test_admin_required_even_for_direct_requests(self):
        for token in ("", "invalid", self.auth.issue_session(time.time() - self.auth.session_seconds)):
            self.client.cookies.set(SESSION_COOKIE, token)
            self.client.headers["x-admin"] = "true"
            response = await self.chat("gpt-6.3-astra", admin=True, disabled=False)
            self.assertEqual(response.status_code, 401)
            self.assertIn("관리자 로그인", response.json()["error"])
            menu = await self.client.get("/api/home-chat/models")
            self.assertTrue(menu.json()["models"][-1]["disabled"])
        self.assertEqual(self.requests, [])

    async def test_public_and_admin_chat_streams(self):
        turns = [{"role": role, "content": role} for role in ("system", "user", "assistant", "user")]
        for model in ("gpt-5.4-mini", "gpt-5.4", "gpt-6.3-astra"):
            if model == "gpt-6.3-astra":
                await self.login()
            response = await self.chat(model, messages=turns, max_tokens=8192, attachments=["info.txt"])
            self.assertEqual(response.status_code, 200)
            self.assertIn("application/x-ndjson", response.headers["content-type"])
            request = self.requests[-1]
            self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
            self.assertEqual(request.headers["authorization"], "Bearer test-key")
            self.assertEqual(
                json.loads(request.content),
                {
                    "model": model,
                    "input": turns,
                    "max_output_tokens": 8192,
                    "stream": True,
                    "store": False,
                },
            )
            first, second, done = map(json.loads, response.iter_lines())
            self.assertEqual(first["content"] + second["content"], "안녕하세요")
            self.assertEqual(done["type"], "done")
            self.assertEqual(done["metrics"]["eval_count"], 3)
            self.assertEqual(done["sources"][0]["title"], "info.txt")
        await self.client.post("/api/admin/logout")
        self.assertEqual((await self.chat("gpt-6.3-astra")).status_code, 401)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(len(self.payments), 6)
        for index in range(0, 6, 2):
            self.assertEqual(self.payments[index]["event_id"], self.payments[index + 1]["event_id"])
            self.assertEqual(self.payments[index + 1]["outcome"], "used")

    async def test_role_replacement_and_closed_ledger(self):
        await self.login()
        self.policy["roles"]["standard_astra"]["model"] = "gpt-test-update"
        self.assertEqual((await self.chat("standard_astra")).status_code, 200)
        self.assertEqual(json.loads(self.requests[0].content)["model"], "gpt-test-update")
        with mock.patch.object(shared_gpt, "reserve", side_effect=shared_gpt.Unavailable(409)):
            self.assertEqual((await self.chat("daily_mini")).status_code, 409)
        self.assertEqual(len(self.requests), 1)

    def report(self, key, text, code="news", public=True, day="2026-11-26"):
        data = dot_store.Report(
            report_key=key,
            category=code,
            category_name=code.upper(),
            report_date=day,
            generated_at=day + "T07:00:00+09:00",
            title=key,
            body_markdown=text,
        )
        rid = dot_store.receive(data, "request")["id"]
        if public:
            dot_store.update(rid, dot_store.Action(action="publish", expected=1), "publish")
        return rid

    async def test_scoped_chat_evidence_uses_only_public_matching_versions(self):
        rid = self.report("water", "가" * 2000 + "광교정수장 추진 내용")
        self.report("draft", "광교정수장 unpublished", public=False)
        self.report("stock", "광교정수장 unselected", code="market")
        self.report("wrong-date", "광교정수장 excluded", day="2026-11-25")
        self.report("other", "unrelated")
        hidden = self.report("hidden", "광교정수장 hidden")
        dot_store.update(hidden, dot_store.Action(action="hide", expected=2), "hide")
        response = await self.chat(
            "daily_mini",
            dot_categories=["news"],
            attachments=["notes.txt"],
            messages=[{"role": "user", "content": "2026년 11월 26일 광교정수장에 대해 알려줘"}],
        )
        self.assertEqual(response.status_code, 200)
        turns = json.loads(self.requests[-1].content)["input"]
        context = json.loads(turns[-2]["content"])
        self.assertEqual(context["total"], 2)
        self.assertEqual([s["id"] for s in context["evidence"]], [rid])
        self.assertIn("광교정수장 추진", context["evidence"][0]["excerpt"])
        for value in ("unpublished", "unselected", "excluded", "unrelated", "hidden"):
            self.assertNotIn(value, turns[-2]["content"])
        done = json.loads(response.text.splitlines()[-1])
        self.assertEqual(done["sources"][0]["url"], "/dot/reports/" + rid)
        self.assertEqual(done["sources"][1]["type"], "FILE")
        self.assertEqual(done["archive"]["start"], "2026-11-26")
        self.assertEqual(len(self.payments), 2)
        self.assertGreater(self.payments[0]["input_bound"], len(turns[-2]["content"].encode()))

    async def test_specific_report_outranks_generic_words_and_output_instructions(self):
        rid = self.report("water", "광교정수장에 AI 도입 추진")
        for i in range(9):
            self.report(f"generic-{i}", "AI 도입 근거 번호와 함께 한 문장", day="2026-12-01")
        response = await self.chat(
            "daily_mini",
            dot_categories=["news"],
            messages=[
                {
                    "role": "user",
                    "content": "광교정수장에 AI 도입을 추진한 곳을 근거 번호와 함께 한 문장으로 알려줘.",
                }
            ],
        )
        event = json.loads(response.text.splitlines()[-1])
        self.assertEqual(event["archive"]["total"], 10)
        self.assertEqual([s["url"] for s in event["sources"]], ["/dot/reports/" + rid])

    async def test_multiple_scopes_count_all_before_limiting_passages(self):
        for i in range(9):
            self.report(f"news-{i}", "반도체 공급망")
        self.report("second", "반도체 기술", code="new-type")
        response = await self.chat(
            "daily_main",
            dot_categories=["new-type", "news", "news"],
            messages=[{"role": "user", "content": "반도체 비교"}],
        )
        event = json.loads(response.text.splitlines()[-1])
        self.assertEqual(event["archive"]["total"], 10)
        self.assertEqual(len(event["sources"]), 6)
        self.assertEqual({s["category"] for s in event["sources"]}, {"NEWS", "NEW-TYPE"})
        response = await self.chat(
            "daily_main", dot_categories=["news"], messages=[{"role": "user", "content": "광교정수장"}]
        )
        event = json.loads(response.text.splitlines()[-1])
        self.assertEqual(event["sources"], [])
        self.assertEqual(event["archive"]["total"], 9)

    async def test_stale_or_invalid_scopes_do_not_fall_back(self):
        self.report("test", "draft", public=False)
        self.report("archived", "inactive", code="inactive")
        dot_store.save_category(
            dot_store.Category(code="inactive", name="INACTIVE", active=False), "deactivate"
        )
        for codes in (["news"], ["inactive"], ["gone"], ["bad'"], "all", None, [{}]):
            response = await self.chat("daily_mini", dot_categories=codes)
            self.assertEqual(response.status_code, 400)
        self.assertFalse(self.requests)
        self.assertFalse(self.payments)

    async def test_withdrawn_while_generating_discards_tokens_and_sources(self):
        rid = self.report("withdraw", "안녕")
        retrieve = main.home_chat.dot_insight.aggregate

        def withdraw(query, codes):
            original = retrieve(query, codes)
            dot_store.update(rid, dot_store.Action(action="hide", expected=2), "hide")
            return original

        with mock.patch.object(main.home_chat.dot_insight, "aggregate", side_effect=withdraw):
            response = await self.chat("daily_mini", dot_categories=["news"])
        self.assertEqual(response.json()["type"], "error")
        self.assertNotIn("안녕", response.text)
        self.assertNotIn(rid, response.text)
        self.assertEqual(self.payments[-1]["outcome"], "used")

    async def test_home_models_are_allowlisted(self):
        await self.login()
        for model in ("upstage:solar-pro4", "ollama:qwen3", "gpt-6.3", "other", ["gpt-5.4"]):
            self.assertEqual((await self.chat(model)).status_code, 400)
        response = await self.chat("gpt-5.4", messages=[{"type": "item_reference", "id": "test"}])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.requests, [])

    async def test_failures_do_not_expose_provider_details_or_fall_back(self):
        self.events = [{"type": "response.failed", "response": {"error": "private details"}}]
        response = await self.chat("gpt-5.4")
        self.assertEqual(response.json()["type"], "error")
        self.assertEqual(self.payments[-1]["outcome"], "unknown")
        self.assertNotIn("private details", response.text)
        with mock.patch.dict(os.environ, {"OpenAI_API_KEY": ""}):
            response = await self.chat("gpt-5.4")
            self.assertEqual(response.status_code, 503)
        self.assertEqual(len(self.requests), 1)
