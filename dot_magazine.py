"""Derived views for the Dot newsletters. Never rewrite the stored Markdown."""

import hashlib
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from zoneinfo import ZoneInfo

import holidays
from markdown_it import MarkdownIt

NY = ZoneInfo("America/New_York")
NEWSLETTERS = {"ai-news", "nvda-investment"}


def sections(report):
    """Use block offsets so quoted headings and code examples cannot become articles."""
    body = report["body_markdown"]
    if report["category"] not in NEWSLETTERS or "####" not in body or "자세히" not in body:
        return []
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tokens = MarkdownIt("commonmark").parse(body)
    headings = []
    for i, token in enumerate(tokens):
        if token.type != "heading_open" or token.level or token.markup not in ("##", "###", "####"):
            continue
        title = tokens[i + 1].content.strip()
        if token.tag == "h4" and not re.fullmatch(r"[*_\s]*자세히\s*보기[*_\s]*", title):
            continue
        headings.append((token.map[0], token.tag, title))

    # A block runs to the next recognised heading. Keep even sections without articles.
    parts = []
    counts = defaultdict(int)
    story = None
    if headings and headings[0][0]:
        parts.append({"title": "", "intro": "\n".join(lines[: headings[0][0]]), "stories": []})
    for index, (start, tag, title) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        content = "\n".join(lines[start + 1 : end])
        if tag == "h2":
            parts.append({"title": title, "intro": content, "stories": []})
            story = None
        elif tag == "h3":
            if not parts:
                parts.append({"title": "", "intro": "", "stories": []})
            counts[title] += 1
            key = hashlib.sha256(f"{title}\n{counts[title]}".encode()).hexdigest()[:16]
            story = {"title": title, "anchor": "article-" + key, "lead": content, "detail": ""}
            parts[-1]["stories"].append(story)
        elif story is not None and not story["detail"]:
            story["detail"] = content
        else:
            # Orphan or repeated detail markers are still part of the original text.
            if not parts:
                parts.append({"title": "", "intro": "", "stories": []})
            block = story if story is not None else parts[-1]
            block["detail" if story is not None else "intro"] += "\n" + "\n".join(lines[start:end])
    return parts if any(s["detail"].strip() for p in parts for s in p["stories"]) else []


@lru_cache(maxsize=16)
def _calendar(year):
    return (
        holidays.financial_holidays("XNAS", years=year, expand=False),
        holidays.financial_holidays("XNAS", years=year, categories="half_day", expand=False),
    )


def sessions(report):
    """Last 30 completed Nasdaq regular sessions at issue time, in exchange-local dates."""
    generated = datetime.fromisoformat(report["generated_at"]).astimezone(NY)
    report_day = date.fromisoformat(report["report_date"])
    if report_day.year < 1971:
        return []
    day = min(generated.date(), report_day - timedelta(days=1))
    days = []
    while len(days) < 30 and 1971 <= day.year <= 2100:
        closed, early = _calendar(day.year)
        completed = day < generated.date() or generated.hour >= (13 if day in early else 16)
        if day.weekday() < 5 and day not in closed and completed:
            days.append(day.isoformat())
        day -= timedelta(days=1)
    return days[::-1]


def prices(db, report, generated_at):
    days = sessions(report)
    if not days:
        return []
    rows = db.execute(
        """SELECT m.as_of,m.code,m.value,m.id,m.source_id FROM report_metrics m
           JOIN visible v USING(id,version)
           WHERE v.category='nvda-investment' AND v.report_date<=? AND v.generated_at<=?
           AND m.as_of BETWEEN ? AND ? AND m.as_of<v.report_date
           AND m.subject='NVDA' AND m.kind='observed' AND m.value IS NOT NULL
           AND ((m.code='regular_close' AND m.unit='USD') OR (m.code='change_pct' AND m.unit='%'))
           ORDER BY v.generated_at DESC,m.id,m.source_id""",
        (report["report_date"], generated_at, days[0], days[-1]),
    )
    observations = defaultdict(dict)
    for row in rows:
        value = Decimal(row["value"])
        if row["code"] == "regular_close" and value <= 0:
            continue
        observations[row["as_of"], row["code"]].setdefault(value, row)
    result = []
    for day in days:
        point = {"day": day}
        for code, field in (("regular_close", "close"), ("change_pct", "change")):
            values = observations[day, code]
            point[field] = None
            if len(values) == 1:
                row = next(iter(values.values()))
                point[field] = row["value"]
                point[field + "_report"] = row["id"]
                point[field + "_source"] = row["source_id"]
            elif values:
                point[field + "_conflict"] = True
        result.append(point)
    return result
