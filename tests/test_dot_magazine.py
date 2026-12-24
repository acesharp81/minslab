import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dot_insight
import dot_magazine
import dot_store
import home_chat

BODY = """머리말
## 커버 스토리 · 국내
### 첫 기사
**핵심 지표:** 20건
**핵심 요약:** 요약
**의미:** 의미
#### 자세히 보기
첫 번째 본문

```
### 예시 제목
```
> ## 인용

## 기업
### 두 번째 기사
**핵심 요약:** 투자 소식
#### 자세히 보기
수원정수장 실증 결과
[발표](https://example.org/news)
## 부록
고지문
"""


class MagazineTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(dot_store, "DB", root / "reports.db"))

    def register(self, key, metrics=(), *, day="2026-12-24", publish=True, body=BODY):
        report = dot_store.Report(
            report_key=key,
            category="nvda-investment",
            category_name="브리핑",
            title="오늘의 기사",
            report_date=day,
            generated_at=day + "T07:00:00+09:00",
            body_markdown=body,
            sources=[{"id": "S1", "url": "https://example.org/news", "title": "발표"}],
            metrics=list(metrics),
        )
        rid = dot_store.receive(report, "req")["id"]
        if publish:
            dot_store.update(rid, dot_store.Action(action="publish", expected=1), "publish")
        return rid

    def test_article_boundaries_and_rag_target(self):
        rid = self.register("today")
        info = dot_store.detail(rid)
        parts = info["sections"]
        self.assertEqual(info["body_markdown"], BODY.strip())
        self.assertEqual([len(p["stories"]) for p in parts], [0, 1, 1, 0])
        self.assertIn("고지문", parts[-1]["intro"])
        first = parts[1]["stories"][0]
        second = parts[2]["stories"][0]
        self.assertIn("핵심 지표", first["lead"])
        self.assertIn("### 예시 제목", first["detail"])
        self.assertNotIn("수원정수장", first["detail"])
        self.assertIn("https://example.org/news", second["detail"])
        query = dot_insight.Question(question="수원정수장")
        data = dot_insight.aggregate(query)
        evidence = data["evidence"][0]
        self.assertEqual(evidence["anchor"], second["anchor"])
        self.assertNotIn("첫 번째 본문", evidence["excerpt"])
        sources = []
        home_chat.ArchiveContext(query, ["nvda-investment"], data).ground([], sources)
        self.assertEqual(sources[0]["url"], "/dot/reports/" + rid + "#" + second["anchor"])
        self.assertEqual(sources[0]["title"], second["title"])

    def test_legacy_and_duplicate_headlines(self):
        old = "## 구분\n### 소식\n예전 본문\n```\n#### 자세히 보기\n```"
        rid = self.register("old", body=old)
        self.assertEqual(dot_store.detail(rid)["sections"], [])
        self.assertNotIn(
            "anchor", dot_insight.aggregate(dot_insight.Question(question="소식"))["evidence"][0]
        )
        data = {"category": "ai-news", "body_markdown": BODY.replace("두 번째 기사", "첫 기사")}
        sections = dot_magazine.sections(data)
        self.assertNotEqual(sections[1]["stories"][0]["anchor"], sections[2]["stories"][0]["anchor"])

    def test_market_calendar_early_close_and_weekend(self):
        for day, hour, expected in (
            ("2026-12-25", "02", "2026-12-23"),
            ("2026-12-25", "04", "2026-12-24"),
            ("2026-12-28", "07", "2026-12-24"),
            ("2026-04-04", "07", "2026-04-02"),
        ):
            days = dot_magazine.sessions(
                {"report_date": day, "generated_at": day + "T" + hour + ":10:00+09:00"}
            )
            self.assertEqual(len(set(days)), 30)
            self.assertEqual(days[-1], expected)
            self.assertNotIn("2026-11-26", days)

    def test_exact_closes_only_in_public_as_of_window(self):
        def metric(day, value="140.81", code="regular_close", kind="observed", unit="USD"):
            return {
                "subject": "NVDA",
                "code": code,
                "kind": kind,
                "as_of": day,
                "unit": unit,
                "value": value,
                "source_id": "S1",
            }

        rid = self.register(
            "edition",
            [
                metric("2026-12-23"),
                metric("2026-12-23", "4.36", "change_pct", unit="%"),
                metric("2026-12-22", "138"),
                metric("2026-12-21", "141", "regular_close_approx"),
                metric("2026-12-20"),
                metric("2026-12-18", kind="forecast"),
                metric("2026-12-17", kind="reported"),
                metric("2026-12-16", unit="KRW"),
                metric("2026-12-15", None),
                metric("2026-11-26"),
                metric("2026-12-24"),
            ],
        )
        self.register("again", [metric("2026-12-23", "140.810"), metric("2026-12-22", "139")])
        self.register("private", [metric("2026-12-18")], publish=False)
        self.register("future", [metric("2026-12-17")], day="2026-12-25")
        days = {d["day"]: d for d in dot_store.detail(rid)["sessions"]}
        self.assertEqual(sum(p["close"] is not None for p in days.values()), 1)
        self.assertEqual(days["2026-12-23"]["change"], "4.36")
        self.assertTrue(days["2026-12-22"]["close_conflict"])
        self.assertNotIn("2026-12-20", days)
        self.assertNotIn("2026-12-24", days)
