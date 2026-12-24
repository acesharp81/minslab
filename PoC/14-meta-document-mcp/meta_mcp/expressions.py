"""Summaries use the current mapped approvals. The parent snapshot stays immutable."""

import re
from decimal import Decimal

from .evidence import DAY, matches_for, parse_day
from .metadata import AMOUNT, fits
from .package import DocumentError


def current(job, key):
    config = job.get("summary")
    if config and config["active"] is not None and config["output"] == key:
        return config["versions"][config["active"] - 1]


def resolved_inputs(job):
    origin = job["origin"]
    result = {}
    for key, original in origin["inputs"].items():
        targets = [k for k, source in origin["mapping"].items() if source == key]
        if not targets:
            result[key] = original
            continue
        reviews = [job["reviews"][k] for k in targets]
        first = reviews[0]
        fact = next((f for f in matches_for(job, targets[0]) if f["id"] == first["fact_id"]), None)
        pending = any(
            item["state"] != "confirmed"
            or not item["value"]
            or item["confirmed_by"] != job["reviewer"]
            or (item["value"], item["fact_id"]) != (first["value"], first["fact_id"])
            for item in reviews
        )
        result[key] = {
            "label": original["label"],
            "fact": fact,
            "pending": pending,
            "versions": {k: job["reviews"][k]["version"] for k in targets},
            **{
                k: first.get(k)
                for k in ("value", "reason", "evidence", "confirmed_at", "fact_version", "version")
            },
        }
    return result


def selection(job, keys, *, strict=True):
    inputs = resolved_inputs(job)
    if (
        not isinstance(keys, list)
        or not keys
        or len(keys) > len(inputs)
        or any(not isinstance(k, str) or k not in inputs for k in keys)
        or len(set(keys)) != len(keys)
    ):
        raise DocumentError("REVIEW_REQUIRED", "근거가 있는 확정 항목을 하나 이상 선택하세요.")
    rows = [inputs[k] for k in keys]
    for item in rows:
        if item.get("pending"):
            if not strict:
                continue
            raise DocumentError(
                "REVIEW_REQUIRED", f"{item['label']} 항목을 같은 값과 근거로 먼저 확정하세요."
            )
        fact = item["fact"]
        if not fact:
            if not item["evidence"].strip() or not item["reason"].strip():
                raise DocumentError("REVIEW_REQUIRED", "직접 입력한 사실의 확인 근거가 없습니다.")
            continue
        src = next((s for s in job["sources"] if s["id"] == fact["source"]), None)
        line = next((b for b in src["blocks"] if b["block"] == fact["block"]), None) if src else None
        if (
            not line
            or src["project_id"] != job["project_id"]
            or fact["project_id"] != job["project_id"]
            or src["as_of"] != fact["as_of"]
            or fact["version"] != item["fact_version"]
            or line["text"][slice(*fact["range"])] != fact["quote"]
        ):
            raise DocumentError("AMBIGUOUS_BINDING", "요약 근거와 확정 당시의 원문 위치가 다릅니다.")
    return rows


def compose(job, rule, *, strict=True):
    rows = selection(job, rule["inputs"], strict=strict)
    return " · ".join(item["value"] for item in rows)


def versions(job, active):
    inputs = resolved_inputs(job)
    return {k: inputs[k].get("versions", inputs[k]["version"]) for k in active["inputs"]}


def mentions(text):
    units = {"원": 1, "천원": 1000, "만원": 10000, "억원": 100000000, "조원": 1000000000000}
    for match in AMOUNT.finditer(text):
        amount = re.sub(r"[,\s]", "", match[0])
        number, unit = re.fullmatch(r"([\d.]+)(.+)", amount).groups()
        yield "money", Decimal(number) * units[unit]
    for match in DAY.finditer(text):
        yield "date", parse_day(match[0])


def change(job, *, limit=None, inputs=None, version=None, restore=False):
    config = job.get("summary")
    if not config:
        raise DocumentError("INVALID_VALUE", "요약을 연결한 작업에서만 규칙을 변경할 수 있습니다.")
    key = config["output"]
    versions = config["versions"]
    if restore:
        if type(version) is not int or not 1 <= version <= len(versions):
            raise DocumentError("VERSION_MISMATCH", "복구할 규칙 버전을 확인하세요.")
    else:
        maximum = job["form"]["rules"][key]["limit"]
        if type(limit) is not int or not 1 <= limit <= maximum or len(versions) >= 50:
            raise DocumentError(
                "INVALID_VALUE", f"1~{maximum}자 이내로 규칙을 50개까지 만들 수 있습니다.", [key]
            )
        selection(job, inputs, strict=False)
        version = len(versions) + 1
        versions.append(
            {"version": version, "parent": config["active"], "limit": limit, "inputs": inputs}
        )
    config["active"] = version
    return key


def validate(job, key, item, rule):
    active = current(job, key)
    rows = selection(job, active["inputs"])
    if item.get("input_versions") != versions(job, active):
        raise DocumentError(
            "VERSION_MISMATCH", "요약에 사용한 값이 변경되었습니다. 다시 확인하세요.", [key]
        )
    if item.get("expression_version") != active["version"] or item["fact_id"] is not None:
        raise DocumentError("VERSION_MISMATCH", "요약 규칙이 변경되었습니다. 다시 확인하세요.", [key])
    if not item["value"].strip():
        raise DocumentError("REVIEW_REQUIRED", "요약 문구를 확인하세요.", [key])
    if len(item["value"]) > active["limit"] or not fits(rule, item["value"]):
        raise DocumentError(
            "INVALID_VALUE", f"확정 근거에 맞춰 공백 포함 {active['limit']}자 이내로 작성하세요.", [key]
        )
    grounded = {m for row in rows for m in mentions(row["value"])}
    if any(m not in grounded for m in mentions(item["value"])):
        raise DocumentError(
            "REVIEW_REQUIRED", "요약의 금액이나 날짜가 선택한 확정값과 다릅니다. 다시 조합하세요.", [key]
        )
    for source, row in zip(active["inputs"], rows, strict=True):
        old = job["origin"]["inputs"][source]["value"]
        if len(old) >= 3 and old in item["value"] and not any(old in r["value"] for r in rows):
            raise DocumentError(
                "REVIEW_REQUIRED", "요약에 변경 전 값이 남아 있습니다. 다시 조합하세요.", [key]
            )
