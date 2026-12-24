import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import admin_auth
import dot_store
import dot_web
import main
import shared_gpt

API = "/api/v1/dot"
ADMIN = "/api/admin/dot"
SAMPLE = {
    "report_key": "nvda-2026-12-24",
    "category": "nvda-investment",
    "category_name": "엔비디아 투자 브리핑",
    "report_date": "2026-12-24",
    "generated_at": "2026-12-24T07:02:00+09:00",
    "title": "엔비디아 소식",
    "sources": [
        {"id": "S1", "url": "https://example.org/press", "title": "원문", "event_date": "2026-12-23"}
    ],
    "metrics": [
        {
            "code": "change_pct",
            "subject": "NVDA",
            "unit": "%",
            "as_of": "2026-12-23",
            "value": "-5.25",
            "kind": "observed",
            "source_id": "S1",
        }
    ],
    "body_markdown": "**본문** [악성](javascript:alert(1))",
}
KEY = "x" * 48
HEAD = {"x-dot-request": "1"}


class Archive(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(dot_store, "DB", self.temp / "test.sqlite3"))
        self.enterContext(patch.object(dot_web, "TOKEN", self.temp / "token"))
        self.enterContext(patch.object(dot_web, "RATE", {}))
        self.enterContext(patch.dict(os.environ, {"DOT_REPORT_TOKEN": KEY, "OPENAI_API_KEY": "test"}))
        self.enterContext(
            patch.object(main, "ADMIN_AUTH", admin_auth.AdminAuth(password="test", secret="private"))
        )
        self.explain = self.enterContext(patch.object(shared_gpt, "explain", return_value="분석 [1]"))
        self.enterContext(
            patch.object(
                shared_gpt,
                "catalog",
                return_value={
                    "version": 1,
                    "roles": {r: {"model": "gpt-" + r, "label": r} for r in shared_gpt.ORDER},
                },
            )
        )
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://testserver")
        )
        self.admin = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app), headers=HEAD, base_url="https://testserver"
            )
        )
        self.admin.cookies.set(admin_auth.SESSION_COOKIE, main.ADMIN_AUTH.issue_session())

    async def ingest(self, **changes):
        return await self.client.post(
            API + "/reports", json={**SAMPLE, **changes}, headers={"authorization": "Bearer " + KEY}
        )

    async def action(self, rid, expected, action, **data):
        return await self.admin.post(
            ADMIN + "/reports/" + rid, json=dict(expected=expected, action=action, **data)
        )

    async def public(self):
        return (await self.client.get(API + "/reports")).json()

    async def test_archive_has_no_login_detour_and_test_records_stay_private(self):
        test = (await self.ingest(report_key="test-dots-private")).json()
        self.assertEqual((await self.action(test["id"], 1, "publish")).status_code, 422)
        real = (await self.ingest(body_markdown="사용성 테스트 분석")).json()
        self.assertEqual((await self.action(real["id"], 1, "publish")).status_code, 200)
        for url in ("/dot", "/dot/reports/" + real["id"]):
            response = await self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('href="/admin', response.text)
        for client, path in [(self.client, API), (self.admin, ADMIN)]:
            results = (await client.get(path + "/reports")).json()
            self.assertEqual(results["total"], 1)
            self.assertEqual(results["items"][0]["id"], real["id"])
        self.assertEqual((await self.client.get("/dot/reports/" + test["id"])).status_code, 404)
        self.assertEqual((await self.client.get(ADMIN + "/reports")).status_code, 401)

    async def test_idempotence_visibility_edit_and_correction(self):
        first = (await self.ingest()).json()
        rid = first["id"]
        self.assertEqual((await self.ingest()).json()["result"], "duplicate")
        self.assertEqual((await self.ingest(title="冲突")).status_code, 409)
        self.assertEqual((await self.public())["categories"], [])
        for url in ("/dot/reports/" + rid, API + "/reports/" + rid):
            self.assertEqual((await self.client.get(url)).status_code, 404)
        self.assertEqual((await self.action(rid, 1, "publish")).status_code, 200)
        self.assertEqual((await self.public())["total"], 1)
        self.assertEqual((await self.ingest(source_revision=3, title="정정")).json()["version"], 2)
        self.assertEqual((await self.ingest(source_revision=2)).status_code, 409)
        self.assertEqual((await self.ingest()).json()["version"], 1)
        self.assertEqual((await self.public())["items"][0]["title"], SAMPLE["title"])
        self.assertEqual((await self.action(rid, 2, "publish")).status_code, 409)
        data = (await self.admin.get(ADMIN + "/reports/" + rid)).json()["data"]
        data["title"] = "검수"
        self.assertEqual((await self.action(rid, 3, "edit", change=data)).status_code, 200)
        self.assertEqual((await self.action(rid, 4, "publish")).status_code, 200)
        self.assertEqual((await self.client.get(API + "/reports/" + rid)).json()["title"], "검수")
        self.assertEqual((await self.action(rid, 5, "hide")).status_code, 200)
        await self.ingest(source_revision=4)
        self.assertEqual((await self.public())["total"], 0)

    async def replace(self, key=SAMPLE["report_key"], **changes):
        return await self.client.put(
            API + "/reports/" + key,
            json={**SAMPLE, "source_revision": 2, "title": "정정본", **changes},
            headers={"authorization": "Bearer " + KEY},
        )

    async def test_same_url_update_and_concurrent_retries(self):
        first = (await self.ingest(body_markdown="이전 본문")).json()
        rid = first["id"]
        await self.action(rid, 1, "publish")
        changes = {"body_markdown": "신규발표 정정", "sources": [], "metrics": []}
        results = await asyncio.gather(*(self.replace(**changes) for _ in range(5)))
        self.assertEqual(sum(r.json()["result"] == "corrected" for r in results), 1)
        for response in results:
            record = response.json()
            self.assertEqual(response.status_code, 200)
            self.assertEqual((record["id"], record["url"]), (rid, first["url"]))
            self.assertEqual((record["published_version"], record["status"]), (2, "published"))
        self.assertEqual((await self.public())["total"], 1)
        detail = (await self.client.get(API + "/reports/" + rid)).json()
        self.assertEqual(detail["body_markdown"], changes["body_markdown"])
        self.assertEqual(detail["sources"], [])
        self.assertEqual(
            (await self.client.get(API + "/reports", params={"q": "이전 본문"})).json()["total"], 0
        )
        sql = await self.client.post(
            API + "/insights", headers=HEAD, json={"question": "엔비디아 5% 이상 하락", "role": "sql"}
        )
        self.assertEqual(sql.json()["nvda"]["days"], 0)
        self.assertEqual(sql.json()["evidence"][0]["excerpt"], changes["body_markdown"])
        old = (await self.admin.get(ADMIN + "/reports/" + rid + "?version=1")).json()
        self.assertEqual(old["data"]["body_markdown"], "이전 본문")
        self.assertEqual((await self.replace(source_revision=1)).json()["error"], "stale_revision")
        self.assertEqual((await self.replace(title="충돌")).json()["error"], "revision_conflict")
        self.assertEqual((await self.replace(source_revision=4)).json()["error"], "revision_gap")

    async def test_replace_requires_existing_key_and_preserves_privacy(self):
        path = API + "/reports/" + SAMPLE["report_key"]
        self.assertEqual((await self.client.put(path, json=SAMPLE)).status_code, 401)
        self.assertEqual((await self.replace()).status_code, 404)
        rid = (await self.ingest()).json()["id"]
        for mismatch in ({"key": "wrong"}, {"category": "wrong"}, {"report_date": "2026-12-23"}):
            self.assertEqual((await self.replace(**mismatch)).json()["error"], "report_identity_mismatch")
        self.assertEqual((await self.replace()).json()["status"], "draft")
        await self.action(rid, 2, "publish")
        image = {"url": "https://example.org/image", "rights": "test", "alt": "사진", "source_id": "S1"}
        pending = (await self.replace(source_revision=3, image=image)).json()
        self.assertEqual((pending["status"], pending["published_version"]), ("draft", 2))
        self.assertEqual((await self.action(rid, 4, "hide")).status_code, 200)
        self.assertEqual((await self.replace(source_revision=4)).json()["status"], "draft")
        self.assertEqual((await self.public())["total"], 0)
        data = (await self.admin.get(ADMIN + "/reports/" + rid)).json()["data"]
        await self.action(rid, 6, "edit", change=data)
        self.assertEqual((await self.replace(source_revision=5)).json()["error"], "editor_review_required")

    async def test_permissions_and_input(self):
        self.assertEqual((await self.client.get(ADMIN + "/reports")).status_code, 401)
        redirect = await self.client.get("/admin/dot?tab=models")
        self.assertEqual(redirect.status_code, 303)
        self.assertEqual(redirect.headers["location"], "/admin?next=/admin/dot%3Ftab%3Dmodels")
        self.assertEqual((await self.client.post(API + "/reports", json=SAMPLE)).status_code, 401)
        self.assertEqual(
            (
                await self.admin.post(ADMIN + "/categories", headers={"origin": "https://other"}, json={})
            ).status_code,
            403,
        )
        self.assertEqual(
            (
                await self.client.post(
                    API + "/reports", headers={"authorization": "Bearer " + KEY}, content="NO"
                )
            ).status_code,
            415,
        )
        self.assertEqual((await self.ingest(body_markdown="가" * 300000)).status_code, 413)
        for change in (
            {"status": "published"},
            {"generated_at": "2026-12-24T07:00:00"},
            {"report_date": "2026-02-31"},
            {"category_name": None},
            {"sources": []},
            {"sources": [{"id": "S1", "title": "x", "url": "javascript:x"}]},
        ):
            self.assertEqual((await self.ingest(**change)).status_code, 422)
        rid = (
            await self.ingest(
                image={"url": "https://example.org/image", "rights": "test", "alt": "IMG", "source_id": "S1"}
            )
        ).json()["id"]
        self.assertEqual((await self.action(rid, 1, "publish")).status_code, 422)
        self.assertEqual((await self.action(rid, 1, "publish", rights_checked=True)).status_code, 200)
        self.assertEqual((await self.ingest(report_key="a", category="different")).status_code, 409)
        self.assertEqual((await self.ingest(report_key="b", category_name="이름 충돌")).status_code, 409)
        self.assertEqual((await self.client.get(API + "/unknown")).status_code, 404)
        self.assertEqual((await self.client.put(API + "/reports")).status_code, 405)

    async def test_concurrent_replays(self):
        await self.public()
        responses = await asyncio.gather(*(self.ingest() for _ in range(12)))
        self.assertEqual(sum(r.status_code == 201 for r in responses), 1)
        self.assertEqual(len({r.json()["id"] for r in responses}), 1)

    async def test_changed_publication_during_generation_and_ledger_outage(self):
        rid = (await self.ingest()).json()["id"]
        await self.action(rid, 1, "publish")
        self.explain.side_effect = shared_gpt.Unavailable()
        response = await self.client.post(API + "/insights", headers=HEAD, json={"question": "거래일"})
        self.assertEqual(response.json()["total"], 1)
        self.assertNotIn("answer", response.json())

        async def withdraw(*_):
            await self.action(rid, 2, "hide")
            return "withdrawn private content"

        self.explain.side_effect = withdraw
        response = await self.client.post(API + "/insights", headers=HEAD, json={"question": "거래일"})
        self.assertEqual(response.json()["total"], 0)
        self.assertNotIn("answer", response.json())
        self.assertEqual(response.json()["evidence"], [])

    async def test_complete_aggregation_roles_and_private_exclusion(self):
        for i in range(24):
            rid = (await self.ingest(report_key=str(i), body_markdown="비밀" if i == 23 else "본문")).json()[
                "id"
            ]
            if i < 23:
                await self.action(rid, 1, "publish")
        self.assertEqual(len((await self.public())["items"]), 20)
        self.assertEqual(
            len((await self.client.get(API + "/reports?page=2&q=본문&start=2026-12-24")).json()["items"]), 3
        )
        self.assertEqual((await self.client.get(API + "/reports?end=2026-12-23")).json()["total"], 0)
        for k in (3, 5, 10):
            r = await self.client.post(
                API + "/insights", headers=HEAD, json={"question": "엔비디아 5% 이상 하락", "evidence": k}
            )
            data = r.json()
            self.assertEqual((data["total"], len(data["evidence"]), data["nvda"]["matches"]), (23, k, 1))
            self.assertNotIn("비밀", str(self.explain.await_args))
            self.assertEqual(data["model"], "gpt-daily_main")
        r = await self.client.post(
            API + "/insights", headers=HEAD, json={"question": "x", "role": "light_auto"}
        )
        self.assertEqual(r.status_code, 403)
        for role, chosen in [
            ("auto", "standard_astra"),
            ("light_auto", "light_terra"),
            ("light_luna", "light_luna"),
        ]:
            r = await self.admin.post(API + "/insights", json={"question": "목표가 비교", "role": role})
            self.assertEqual(r.json()["model"], "gpt-" + chosen)
        await self.admin.post(
            ADMIN + "/categories", json={"code": SAMPLE["category"], "name": "비활성", "active": False}
        )
        self.assertEqual((await self.public())["total"], 0)
        r = await self.client.post(API + "/insights", headers=HEAD, json={"question": "엔비디아"})
        self.assertEqual(r.json()["total"], 0)
        self.assertEqual(self.explain.await_count, 6)
