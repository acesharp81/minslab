"""Prepare minimum input and verify model proposals against the original code points."""

import re

from . import context_model, review
from .evidence import fact, status
from .metadata import (
    MAX_SPANS,
    budget_context,
    check_rules,
    compatible_amount,
    defaults,
    fits,
)
from .package import DocumentError


def span(blocks, ref):
    if not isinstance(ref, dict) or not isinstance(ref.get("block"), str):
        raise DocumentError("INVALID_VALUE", "문단과 선택 범위를 확인하세요.")
    p = blocks.get(ref["block"])
    pos = ref.get("range")
    if (
        not p
        or p["locked"]
        or not isinstance(pos, list)
        or len(pos) != 2
        or any(type(i) is not int for i in pos)
        or not 0 <= pos[0] < pos[1] <= len(p["text"])
        or p["text"][slice(*pos)] != ref.get("expect")
    ):
        raise DocumentError("AMBIGUOUS_BINDING", "선택 범위가 원본과 다릅니다. 원문을 다시 확인하세요.")
    return ref["block"], pos[0], pos[1]


def segments(draft, protected, selection):
    """Only unassigned portions of editable paragraphs can be sent for analysis."""
    if not isinstance(protected, list) or len(protected) > 2 * MAX_SPANS:
        raise DocumentError("INVALID_VALUE", "확정하거나 제외한 위치 목록을 확인하세요.")
    blocks = {p["block"]: p for p in draft["blocks"]}
    ranges = [span(blocks, s) for s in [*draft["spans"], *protected]]
    chosen = span(blocks, selection) if selection is not None else None
    parts = {}
    for path, p in blocks.items():
        if p["locked"] or (chosen and path != chosen[0]):
            continue
        left, right = chosen[1:] if chosen else (0, len(p["text"]))
        gaps = [(a, b) for key, a, b in ranges if path == key]
        gaps.extend((i, i) for i in p["stops"])
        for a, b in sorted(gaps) + [(right, right)]:
            if a > left:
                value = p["text"][left : min(a, right)]
                if value.strip():
                    parts[str(len(parts) + 1)] = (path, left, value)
            left = max(left, b)
            if left >= right:
                break
    return parts


def unique_quote(text, quote):
    if (
        not isinstance(quote, str)
        or not 0 < len(quote) <= 500
        or not quote.strip()
        or quote != quote.strip()
        or any(c in quote for c in "{}\n\t\u3000\u00a0")
    ):
        return None
    i = text.find(quote)
    return i if i >= 0 and text.rfind(quote) == i else None


def template_candidates(parts, rows):
    proposals = {}
    for row in rows[:MAX_SPANS]:
        if not isinstance(row, dict) or not isinstance(row.get("segment"), str):
            continue
        part = parts.get(row["segment"])
        if not part:
            continue
        path, offset, text = part
        quote = row.get("quote")
        index = unique_quote(text, quote)
        if index is None or not isinstance(row.get("label"), str):
            continue
        rule = {
            **defaults(row["label"]),
            **{k: row.get(k) for k in ("kind", "limit", "instruction", "required")},
        }
        if rule["label"] == "예산" and rule["kind"] == "number":
            scope = budget_context(text, index)
            label = {"total": "총사업비", "annual": "당해연도 사업비", "spent": "집행액"}.get(scope)
            if label:
                rule.update(label=label, instruction=defaults(label)["instruction"])
        try:
            check_rules({"f1": rule})
        except DocumentError:
            continue
        # Keep examples out of portable names and instructions.
        if (
            not fits(rule, quote)
            or len(quote) > rule["limit"]
            or (len(quote) >= 4 and (quote in rule["label"] or quote in rule["instruction"]))
        ):
            continue
        a = offset + index
        b = a + len(quote)
        key = (path, a, b)
        item = {"block": path, "range": [a, b], "expect": quote, "rule": rule, "method": "context"}
        if key in proposals and proposals[key] != item:
            proposals[key] = None
        else:
            proposals[key] = item
    return [
        value
        for (path, a, b), value in proposals.items()
        if value
        and not any(path == other and (a, b) != (x, y) and x < b and y > a for other, x, y in proposals)
    ]


def missing(job, source_ids, *, local=False):
    sources = {s["id"]: s for s in job["sources"]}
    if (
        not isinstance(source_ids, list)
        or not source_ids
        or len(source_ids) > len(sources)
        or any(not isinstance(k, str) or k not in sources for k in source_ids)
        or len(set(source_ids)) != len(source_ids)
    ):
        raise DocumentError("ACCESS_DENIED", "이 작업의 자료를 선택하세요.")
    if "origin" in job and not local:
        raise DocumentError("INVALID_VALUE", "재사용 작업의 자료는 이전 확정본에 연결되어 있습니다.")
    rules = {
        k: r
        for k, r in review.field_rules(job).items()
        if status(job, k) == "missing"
        and k not in job["reviews"]
        and not job.get("origin", {}).get("mapping", {}).get(k)
    }
    lines = {
        str(i): (src, p)
        for i, (src, p) in enumerate(
            ((sources[k], p) for k in source_ids for p in sources[k]["blocks"]), 1
        )
    }
    return rules, lines


def fact_candidates(job, rules, lines, rows, method="context"):
    found = {}
    for row in rows[: review.MAX_FACTS]:
        if not isinstance(row, dict):
            continue
        key, ref, quote = (row.get(k) for k in ("field", "segment", "quote"))
        if not isinstance(key, str) or key not in rules or not isinstance(ref, str) or ref not in lines:
            continue
        src, p = lines[ref]
        start = unique_quote(p["text"], quote)
        rule = rules[key]
        if start is None or not fits(rule, quote) or len(quote) > rule["limit"]:
            continue
        if not compatible_amount(rule, p["text"], start):
            continue
        if rule["kind"] == "date" and re.search(r"기간|[~∼～–—]|부터", p["text"]):
            continue
        if key == "name" and "과정명" in p["text"]:
            continue
        if key in job["reviews"] or status(job, key) != "missing":
            continue
        result = fact(src, p, key, start, start + len(quote), method)
        if "form" in job:
            result["key"] = "custom." + key
        found[key, ref, start, quote] = result
    if len(job["facts"]) + len(found) > review.MAX_FACTS:
        raise DocumentError("INVALID_VALUE", "후보 수가 한도를 넘었습니다. 자료 한 건을 선택하세요.")
    return list(found.values())


def analyze(draft, params):
    if draft["sha256"] != params["sha256"]:
        raise DocumentError("VERSION_MISMATCH", "양식 원본이 변경되었습니다.")
    parts = segments(draft, params["protected"], params["selection"])
    if not parts:
        raise DocumentError("INVALID_VALUE", "추천할 미확정 문구가 없습니다. 다른 범위를 선택하세요.")
    rows = context_model.predict(parts, params["purpose"])
    values = template_candidates(parts, rows)
    purpose = params["purpose"].replace(" ", "")
    values.sort(key=lambda item: item["rule"]["label"] not in purpose)
    return {"sha256": draft["sha256"], "suggestions": values, "discarded": len(rows) - len(values)}


def find(job, source_ids):
    rules, lines = missing(job, source_ids, local=True)
    if not rules or not lines:
        raise DocumentError("REVIEW_REQUIRED", "아직 검토하지 않은 누락 항목이 없습니다.")
    rows = context_model.field_matches(rules, lines)
    values = fact_candidates(job, rules, lines, rows)
    job["facts"].extend(values)
    return f"원문 위치가 일치하는 문맥 후보 {len(values)}개를 추가했습니다. 직접 근거를 확인하세요."
