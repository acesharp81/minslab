"""Offline nearest-neighbour classifier for Korean value spans and field conditions."""

import json
import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

from .evidence import DAY
from .metadata import AMOUNT, PEOPLE, canonical, defaults

PATTERNS = {
    "title": re.compile(r"[‘“「『〈《'\"]([^‘’“”「」『』〈〉《》'\"\n]{2,80})[’”」』〉》'\"]"),
    "date": DAY,
    "money": AMOUNT,
    "people": PEOPLE,
    "org": re.compile(
        r"(?<!\w)([가-힣]{2,14}?(?:담당관|사업단|위원회|본부|과|팀|국|부))(?=에서|으로|로|[이가은는]|입니다|[.,\s]|$)"
    ),
    "place": re.compile(
        r"(?<!\w)([가-힣A-Za-z0-9·]{2,25}?(?:연수원|교육원|센터|회관|청|관|호텔|대학|학교|공원|도서관|광장|공연장)"
        r"(?:\s+(?:\w{1,15}(?:실|홀|관|층|장)|\w{0,12}강당))?)(?=에서|으로|입니다|에|[.,\s]|$)"
    ),
}


def features(left, right):
    result = Counter()
    for side, raw in (("L", left), ("R", right)):
        compact = re.sub(r"\W+", "", raw)
        text = compact[-14:][::-1] if side == "L" else compact[:14]
        for n in (2, 3):
            for i in range(len(text) - n + 1):
                result[side + text[i : i + n]] += 1 / (1 + 0.14 * i)
    return result


def unit(values):
    norm = math.sqrt(sum(v * v for v in values.values()))
    return {k: v / norm for k, v in values.items()} if norm else {}


@lru_cache(maxsize=1)
def index():
    training = json.loads(
        (Path(__file__).resolve().parents[1] / "examples/context.json").read_text("utf-8")
    )
    records = {}
    for family, label, instruction, texts in training:
        samples = [unit(features(*text.split("{}"))) for text in texts]
        records.setdefault(family, []).append((label, instruction, samples))
    return records


def classify(family, left, right, purpose=""):
    query = unit(features(left, right))
    if not query:
        return None
    ranks = []
    for label, instruction, samples in index()[family]:
        scores = sorted(
            (sum(query.get(k, 0) * w for k, w in sample.items()) for sample in samples), reverse=True
        )
        # Use the three closest contexts. A stated purpose can break a near tie.
        score = 0.7 * scores[0] + 0.2 * scores[1] + 0.1 * scores[2]
        if label in purpose.replace(" ", ""):
            score += 0.05
        ranks.append((score, label, instruction))
    ranks.sort(reverse=True)
    score, label, instruction = ranks[0]
    if score < 0.29 or (len(ranks) > 1 and score - ranks[1][0] < 0.06):
        return None
    rule = defaults(label)
    if family == "date":
        rule.update(kind="date", limit=30)
    if family in ("people", "money"):
        rule.update(kind="number", limit=50)
    rule["instruction"] = instruction
    return rule


def predict(segments, purpose=""):
    """Return exact citations only. Uncertain contexts stay unassigned."""
    rows = []
    for ref, (_, _, text) in segments.items():
        for family, pattern in PATTERNS.items():
            for m in pattern.finditer(text):
                a, b = m.span(1 if family in ("title", "org", "place") else 0)
                left, right = text[max(0, a - 32) : a], text[b : b + 32]
                if family == "date" and (
                    re.match(r"\s*(?:부터|[~∼～–—])", right)
                    or re.search(r"(?:부터|[~∼～–—])\s*$", left)
                    or re.match(r"\s*까지", right)
                    and re.search(r"기간", left)
                ):
                    continue
                rule = classify(family, left, right, purpose)
                if rule:
                    rows.append({"segment": ref, "quote": text[a:b], **rule})
                    if len(rows) >= 120:
                        return rows
    return rows


def field_matches(rules, lines):
    labels = {}
    for k, r in rules.items():
        for name in [r["label"], *r.get("aliases", [])]:
            labels.setdefault(canonical(name), set()).add(k)
    parts = {ref: (p["block"], 0, p["text"]) for ref, (_, p) in lines.items()}
    matches = []
    for item in predict(parts):
        targets = labels.get(canonical(item["label"]), set())
        if len(targets) == 1:
            matches.append(
                {"field": next(iter(targets)), "segment": item["segment"], "quote": item["quote"]}
            )
    return matches
