"""One reviewed value per field. Candidates, expressions and server snapshots stay distinct."""

from __future__ import annotations

import base64
import copy
import time

from . import expressions, forms
from .demo import example
from .document import render
from .evidence import (
    FIELDS,
    MAX_CHARS,
    clean,
    collect,
    distinct_values,
    extract,
    fact,
    identifier,
    matches_for,
    status,
)
from .metadata import amendment_notices, fits, read_metadata
from .package import DocumentError

TEMPLATE = "event"
RULE_VERSION = 1
MAX_SOURCES = 6
MAX_FACTS = 120
TTL = 24 * 3600


def field_rules(job):
    if "form" in job:
        return job["form"]["rules"]
    return {
        key: {"label": label, "instruction": hint, "kind": key, "required": True, "limit": MAX_CHARS}
        for key, (label, hint) in FIELDS.items()
    }


def create(project, version, hwpx=None):
    clean(project, 60, "사업명을 60자 이내로 입력하세요.")
    if hwpx is not None:
        template = forms.run("load", {"hwpx": hwpx})
        version = template["version"]
    elif type(version) is not int or version not in (1, 2):
        raise DocumentError("VERSION_MISMATCH", "서식 버전을 확인하세요.")
    else:
        _, template = example(version)
    now = int(time.time())
    job = {
        "job_id": identifier(),
        "project_id": project,
        "template_id": TEMPLATE,
        "version": version,
        "template_sha256": template["sha256"],
        "rule_version": RULE_VERSION,
        "created": now,
        "expires": now + TTL,
        "revision": 1,
        "reviewer": "session-" + identifier(),
        "sources": [],
        "facts": [],
        "reviews": {},
        "snapshot": None,
        "metrics": {
            "model_calls": 0,
            "model_failures": 0,
            "downloads": 0,
            "edits": 0,
            "manual": 0,
            "reopened": 0,
            "first_completion_seconds": None,
        },
    }
    if hwpx is not None:
        job.update(
            form=template,
            hwpx=hwpx,
            template_id="form-" + template["sha256"],
            template_name=template["name"],
        )
    return job


def template_for(job):
    if "form" in job:
        template = job["form"]
        if (
            job["template_sha256"] != template["sha256"]
            or job["template_id"] != "form-" + template["sha256"]
            or job["version"] != template["version"]
            or job["rule_version"] != RULE_VERSION
        ):
            raise DocumentError("VERSION_MISMATCH", "저장된 양식 버전이 다릅니다.")
        return job["hwpx"], template
    data, template = example(job["version"])
    if (
        template["sha256"] != job["template_sha256"]
        or job["template_id"] != TEMPLATE
        or job["rule_version"] != RULE_VERSION
    ):
        raise DocumentError(
            "VERSION_MISMATCH", "서식이나 작성 조건이 변경되었습니다. 새 작업에서 검토하세요."
        )
    return data, template


def add_notices(job, src, rules):
    affected = set()
    for key, notice in amendment_notices(src, rules):
        items = job.setdefault("notices", {}).setdefault(key, [])
        if notice not in items:
            items.append(notice)
            affected.add(key)
    return affected


def register(job, spec):
    if len(job["sources"]) >= MAX_SOURCES:
        raise DocumentError("INVALID_VALUE", "자료를 6건까지 등록할 수 있습니다.")
    src = collect(spec, job["project_id"], job["sources"])
    if any((s["sha256"], s["as_of"]) == (src["sha256"], src["as_of"]) for s in job["sources"]):
        raise DocumentError("INVALID_VALUE", "같은 기준일의 자료가 등록되어 있습니다.")
    rules = field_rules(job)
    before = {key: distinct_values(job, key) for key in rules}
    additions = list(read_metadata(src, rules) if "form" in job else extract(src))
    if len(additions) + len(job["facts"]) > MAX_FACTS:
        raise DocumentError("INVALID_VALUE", "후보가 너무 많습니다. 필요한 문단만 등록하세요.")
    job["sources"].append(src)
    job["facts"].extend(additions)
    affected = add_notices(job, src, rules)
    for key in rules:
        if key in affected or distinct_values(job, key) != before[key]:
            invalidate(job, key)
    job["snapshot"] = None


def remove_source(job, source_id):
    if not any(s["id"] == source_id for s in job["sources"]):
        raise DocumentError("ACCESS_DENIED", "이 작업의 자료를 선택하세요.")
    job["sources"] = [s for s in job["sources"] if s["id"] != source_id]
    before = {key: distinct_values(job, key) for key in field_rules(job)}
    removed = {f["id"] for f in job["facts"] if f["source"] == source_id}
    job["facts"] = [f for f in job["facts"] if f["source"] != source_id]
    for key, previous in before.items():
        notices = job.get("notices", {}).get(key, [])
        changed = any(n["source"] == source_id for n in notices)
        if changed:
            job["notices"][key] = [n for n in notices if n["source"] != source_id]
        item = job["reviews"].get(key, {})
        lost = item.get("fact_id") in removed
        if lost or changed or distinct_values(job, key) != previous:
            invalidate(job, key)
            if lost:
                item.update(value="", fact_version=None, evidence="", reason="", method="manual")
    job["snapshot"] = None


def invalidate(job, key):
    review = job["reviews"].get(key)
    if review:
        if review["state"] == "confirmed":
            job["metrics"]["reopened"] += 1
        review["state"] = "draft"
        review.pop("confirmed_by", None)
        review.pop("confirmed_at", None)
        if not any(f["id"] == review["fact_id"] for f in matches_for(job, key)):
            review["fact_id"] = None
        if status(job, key) == "conflict":
            review["reason"] = ""
        if "summary" in job:
            output = job["summary"]["output"]
            if (
                key != output
                and job["origin"]["mapping"][key] in expressions.current(job, output)["inputs"]
            ):
                invalidate(job, output)


def check_summary_version(job):
    """Older saved summaries lack the input versions needed to authorize output."""
    if "summary" not in job:
        return
    key = job["summary"]["output"]
    item = job["reviews"][key]
    if item["state"] == "confirmed" and item.get("input_versions") != expressions.versions(
        job, expressions.current(job, key)
    ):
        invalidate(job, key)
        job["snapshot"] = None
        job.pop("grant", None)


def validate(job, key, review):
    value = review["value"]
    rule = field_rules(job)[key]
    if expressions.current(job, key):
        return expressions.validate(job, key, review, rule)
    if value == "" and not rule["required"] and review["fact_id"] is None:
        if status(job, key) == "conflict" and not review["reason"].strip():
            raise DocumentError("REVIEW_REQUIRED", "상충한 값을 비우는 사유를 적어 주세요.", [key])
        return
    if not value.strip():
        raise DocumentError("REVIEW_REQUIRED", "필수값을 입력하세요.", [key])
    if len(value) > rule["limit"] or not fits(rule, value):
        message = (
            f"공백 포함 {rule['limit']}자 이내로 수정하세요."
            if len(value) > rule["limit"]
            else rule["instruction"]
        )
        raise DocumentError("INVALID_VALUE", message, [key])
    facts = matches_for(job, key)
    fact = next((f for f in facts if f["id"] == review["fact_id"]), None)
    if review["fact_id"] is not None and not fact:
        raise DocumentError("ACCESS_DENIED", "현재 작업에서 해당 항목의 근거를 선택하세요.", [key])
    if not fact and not review["evidence"].strip():
        raise DocumentError("REVIEW_REQUIRED", "직접 입력한 값의 확인 근거를 적어 주세요.", [key])
    if (not fact or fact["quote"] != value or status(job, key) == "conflict") and not review[
        "reason"
    ].strip():
        raise DocumentError(
            "REVIEW_REQUIRED", "근거를 선택하거나 값을 보완한 사유를 적어 주세요.", [key]
        )
    if fact:
        src = next((s for s in job["sources"] if s["id"] == fact["source"]), None)
        line = next((p for p in src["blocks"] if p["block"] == fact["block"]), None) if src else None
        a, b = fact["range"]
        if (
            not line
            or line["text"][a:b] != fact["quote"]
            or src["project_id"] != job["project_id"]
            or src["as_of"] != fact["as_of"]
            or review["fact_version"] != fact["version"]
        ):
            raise DocumentError("AMBIGUOUS_BINDING", "인용 위치가 원문과 다릅니다.", [key])
    if review["rule_version"] != RULE_VERSION:
        raise DocumentError("VERSION_MISMATCH", "작성 조건이 변경되었습니다.", [key])


def cite(job, key, selection):
    """A reviewer can supply a precise missing citation without retyping the value."""
    if (
        not isinstance(key, str)
        or key not in field_rules(job)
        or expressions.current(job, key)
        or not isinstance(selection, dict)
        or set(selection) != {"source", "block", "range", "expect"}
    ):
        raise DocumentError("INVALID_VALUE", "인용할 항목과 범위를 확인하세요.")
    src = next((s for s in job["sources"] if s["id"] == selection["source"]), None)
    line = next((p for p in src["blocks"] if p["block"] == selection["block"]), None) if src else None
    pos = selection["range"]
    if not line or not isinstance(pos, list) or len(pos) != 2 or any(type(i) is not int for i in pos):
        raise DocumentError("ACCESS_DENIED", "등록 자료 안에서 한 문단을 선택하세요.")
    a, b = pos
    if not 0 <= a < b <= len(line["text"]) or line["text"][a:b] != selection["expect"]:
        raise DocumentError("AMBIGUOUS_BINDING", "선택한 위치와 원문이 다릅니다.")
    clean(selection["expect"], 500, "한 문단에서 최대 500자까지 선택하세요.")
    known = next(
        (
            f
            for f in matches_for(job, key)
            if (f["source"], f["block"], f["range"]) == (src["id"], line["block"], pos)
        ),
        None,
    )
    if known:
        return known["id"]
    if len(job["facts"]) >= MAX_FACTS:
        raise DocumentError("INVALID_VALUE", "한 작업에 후보를 120개까지 등록할 수 있습니다.")
    row = fact(src, line, key, a, b, "selection")
    if "form" in job:
        row["key"] = "custom." + key
    job["facts"].append(row)
    invalidate(job, key)
    job["snapshot"] = None
    return row["id"]


def review_field(job, key, edits, *, confirm):
    if not isinstance(key, str) or key not in field_rules(job) or not job["sources"]:
        raise DocumentError("REVIEW_REQUIRED", "업무자료 등록 후 항목을 선택하세요.")
    if not isinstance(edits, dict) or edits.keys() != {"value", "fact_id", "reason", "evidence"}:
        raise DocumentError("INVALID_VALUE", "검토할 값과 근거만 보내세요.", [key])
    for k in ("value", "reason", "evidence"):
        clean(edits[k], 500, "각 입력은 한 줄 500자까지 저장할 수 있습니다.", optional=True)
    fact = next((f for f in matches_for(job, key) if f["id"] == edits["fact_id"]), None)
    if edits["fact_id"] is not None and not fact:
        raise DocumentError("ACCESS_DENIED", "현재 작업과 항목에 속한 근거만 선택할 수 있습니다.", [key])
    prev = job["reviews"].get(key, {})
    manual = not fact or fact["quote"] != edits["value"]
    review = {
        **edits,
        "field_id": key,
        "version": prev.get("version", 0) + 1,
        "rule_version": RULE_VERSION,
        "fact_version": fact["version"] if fact else None,
        "method": "manual" if manual else fact["method"],
        "state": "draft",
    }
    expression = expressions.current(job, key)
    if expression:
        if edits["fact_id"] is not None or edits["evidence"] or edits["reason"]:
            raise DocumentError("INVALID_VALUE", "요약의 근거는 규칙에서 선택하세요.", [key])
        review.update(
            method="summary",
            expression_version=expression["version"],
            input_versions=expressions.versions(job, expression),
        )
        manual = False
    if confirm:
        validate(job, key, review)
        review.update(state="confirmed", confirmed_by=job["reviewer"], confirmed_at=int(time.time()))
    if prev.get("state") == "confirmed" and not confirm:
        job["metrics"]["reopened"] += 1
    if confirm and manual:
        job["metrics"]["manual"] += 1
    if prev and prev["value"] != edits["value"]:
        job["metrics"]["edits"] += 1
    if (
        confirm
        and prev
        and job.get("origin", {}).get("mapping", {}).get(key) not in (None, "", "@summary")
    ):
        if not prev.get("rechecked"):
            job["metrics"]["rechecked"] = job["metrics"].get("rechecked", 0) + 1
        review["rechecked"] = True
    elif prev.get("rechecked"):
        review["rechecked"] = True
    if "summary" in job and not expression and prev:
        output = job["summary"]["output"]
        source = job["origin"]["mapping"][key]
        if (
            source in expressions.current(job, output)["inputs"]
            and job["reviews"][output]["state"] == "confirmed"
        ):
            invalidate(job, output)
    job["reviews"][key] = review
    job["snapshot"] = None


def checked_values(job):
    rules = field_rules(job)
    if not job["sources"]:
        raise DocumentError("REVIEW_REQUIRED", "업무자료를 먼저 등록하세요.", list(rules))
    pending = [
        k
        for k in rules
        if job["reviews"].get(k, {}).get("state") != "confirmed"
        or job["reviews"][k].get("confirmed_by") != job["reviewer"]
    ]
    if pending:
        raise DocumentError("REVIEW_REQUIRED", "모든 항목의 근거와 값을 확인해 주세요.", pending)
    for key in rules:
        validate(job, key, job["reviews"][key])
    return {rule["label"]: job["reviews"][key]["value"] for key, rule in rules.items()}


def seal(job):
    if (
        job["snapshot"]
        or not job["sources"]
        or any(job["reviews"].get(k, {}).get("state") != "confirmed" for k in field_rules(job))
    ):
        return
    checked_values(job)
    job["snapshot"] = {
        "id": identifier(),
        "job_id": job["job_id"],
        "template_id": job["template_id"],
        "version": job["version"],
        "sha256": job["template_sha256"],
        "reviews": copy.deepcopy(job["reviews"]),
        "confirmed_by": job["reviewer"],
    }


def authorize(job, template_id, version, snapshot_id):
    data, info = template_for(job)
    if type(version) is not int or version != job["version"] or template_id != job["template_id"]:
        raise DocumentError("VERSION_MISMATCH", "검토한 서식과 버전이 다릅니다.")
    values = checked_values(job)
    snap = job["snapshot"]
    if not snap or snap["id"] != snapshot_id or snap["job_id"] != job["job_id"]:
        raise DocumentError("ACCESS_DENIED", "현재 작업에서 발급한 확정본이 필요합니다.")
    if (
        snap["reviews"] != job["reviews"]
        or snap["version"] != version
        or snap["sha256"] != info["sha256"]
        or snap["confirmed_by"] != job["reviewer"]
        or snap["template_id"] != template_id
    ):
        raise DocumentError("VERSION_MISMATCH", "검토 내용이 변경되었습니다.")
    return data, info, values


def generate(job, template_id, version, snapshot_id):
    data, info, values = authorize(job, template_id, version, snapshot_id)
    if "form" in job:
        result = forms.run("generate", {"hwpx": data, "sha256": info["sha256"], "values": values})
        content, report = base64.b64decode(result["hwpx"]), result["report"]
    else:
        content, report = render(data, values, info["sha256"])
    job["metrics"]["downloads"] += 1
    if job["metrics"]["first_completion_seconds"] is None:
        job["metrics"]["first_completion_seconds"] = int(time.time()) - job["created"]
    return content, report


def view(job):
    _, template = template_for(job)
    fields = [
        {
            "id": key,
            **rule,
            "key": ("custom." if "form" in job else "event.") + key,
            "status": status(job, key),
            "bindings": sum(m["field"] == rule["label"] for m in template["bindings"]),
        }
        for key, rule in field_rules(job).items()
    ]
    for field in fields:
        active = expressions.current(job, field["id"])
        if active:
            field.update(max_limit=field["limit"], limit=active["limit"], status="candidate")
    summary = {}
    if "summary" in job:
        output = job["summary"]["output"]
        active = expressions.current(job, output)
        summary["summary_inputs"] = expressions.resolved_inputs(job)
        summary["summary_outdated"] = job["reviews"][output].get(
            "input_versions"
        ) != expressions.versions(job, active)
    return {
        **{k: v for k, v in job.items() if k not in ("reviewer", "snapshot", "form", "hwpx", "grant")},
        "connected": bool(job.get("grant")),
        **summary,
        "snapshot_id": job["snapshot"]["id"] if job["snapshot"] else None,
        "fields": fields,
        "blocks": template["blocks"],
        "bindings": template["bindings"],
    }
