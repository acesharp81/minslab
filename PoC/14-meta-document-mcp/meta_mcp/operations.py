"""Read-only document operations, independent of the client and the MCP SDK."""

from . import expressions, review
from .evidence import matches_for, status
from .package import DocumentError

TOOLS = {
    "template_get": {"template_id", "version"},
    "metadata_extract": {"job_id", "field_ids", "source_refs"},
    "metadata_validate": {"job_id", "template_id", "version", "snapshot_id"},
    "document_generate": {"job_id", "template_id", "version", "snapshot_id"},
}


def allowed_ids(ids, allowed):
    return (
        isinstance(ids, list)
        and 0 < len(ids) <= len(allowed)
        and all(isinstance(i, str) and i in allowed for i in ids)
        and len(set(ids)) == len(ids)
    )


def check(job, tool, args):
    if (
        not isinstance(tool, str)
        or tool not in TOOLS
        or not isinstance(args, dict)
        or args.keys() != TOOLS[tool]
    ):
        raise DocumentError("INVALID_VALUE", "도구와 요청 항목을 확인하세요.")
    if args.get("job_id", job["job_id"]) != job["job_id"]:
        raise DocumentError("ACCESS_DENIED", "연결된 작업만 사용할 수 있습니다.")
    review.template_for(job)
    if tool == "metadata_extract":
        if not allowed_ids(args["field_ids"], review.field_rules(job)) or not allowed_ids(
            args["source_refs"], {s["id"] for s in job["sources"]}
        ):
            raise DocumentError("ACCESS_DENIED", "이 작업에 등록된 자료와 항목을 선택하세요.")
    elif (
        type(args["version"]) is not int
        or args["version"] != job["version"]
        or args["template_id"] != job["template_id"]
    ):
        raise DocumentError("VERSION_MISMATCH", "연결한 양식과 버전을 확인하세요.")


def candidates(job, key, refs):
    rule = expressions.current(job, key)
    if not rule:
        subset = {
            **job,
            "facts": [f for f in job["facts"] if f["source"] in refs],
            "notices": {key: [n for n in job.get("notices", {}).get(key, []) if n["source"] in refs]},
        }
        return {
            "id": key,
            "status": status(subset, key),
            "candidates": matches_for(subset, key),
            "notices": subset["notices"][key],
        }
    # A summary is an expression. Only return the selected source citations, never the full draft.
    inputs = expressions.resolved_inputs(job)
    matched = []
    for source in rule["inputs"]:
        item = inputs[source]
        fact = item["fact"]
        if (
            not item.get("pending")
            and fact
            and fact["source"] in refs
            and fact["quote"] == item["value"]
        ):
            matched.append(fact)
    return {
        "id": key,
        "status": "candidate" if len(matched) == len(rule["inputs"]) else "missing",
        "candidates": [],
        "expression_version": rule["version"],
        "input_facts": matched,
    }


def query(job, tool, args):
    if tool == "template_get":
        return {
            "ok": True,
            "fields": review.view(job)["fields"],
            "template_id": job["template_id"],
            "version": job["version"],
            "source_refs": [s["id"] for s in job["sources"]],
        }
    if tool == "metadata_extract":
        # Registration has already indexed exact quotes. Filter before classifying conflicts.
        return {
            "ok": True,
            "fields": [candidates(job, key, args["source_refs"]) for key in args["field_ids"]],
        }
    if tool == "metadata_validate":
        review.authorize(job, args["template_id"], args["version"], args["snapshot_id"])
        return {"ok": True, "violations": [], "field_ids": list(review.field_rules(job))}
    raise DocumentError("INVALID_VALUE", "조회할 도구를 확인하세요.")
