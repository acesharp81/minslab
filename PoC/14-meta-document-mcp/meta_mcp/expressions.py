"""A bounded summary operation over selected, frozen evidence. No code or model execution."""

from .metadata import fits
from .package import DocumentError


def current(job, key):
    config = job.get("summary")
    if config and config["active"] is not None and config["output"] == key:
        return config["versions"][config["active"] - 1]


def selection(job, keys):
    inputs = job["origin"]["inputs"]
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


def compose(job, rule):
    rows = selection(job, rule["inputs"])
    return " · ".join(item["value"] for item in rows)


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
        selection(job, inputs)
        version = len(versions) + 1
        versions.append(
            {"version": version, "parent": config["active"], "limit": limit, "inputs": inputs}
        )
    config["active"] = version
    return key


def validate(job, key, item, rule):
    active = current(job, key)
    selection(job, active["inputs"])
    if item.get("expression_version") != active["version"] or item["fact_id"] is not None:
        raise DocumentError("VERSION_MISMATCH", "요약 규칙이 변경되었습니다. 다시 확인하세요.", [key])
    if not item["value"].strip():
        raise DocumentError("REVIEW_REQUIRED", "요약 문구를 확인하세요.", [key])
    if len(item["value"]) > active["limit"] or not fits(rule, item["value"]):
        raise DocumentError(
            "INVALID_VALUE", f"확정 근거에 맞춰 공백 포함 {active['limit']}자 이내로 작성하세요.", [key]
        )
