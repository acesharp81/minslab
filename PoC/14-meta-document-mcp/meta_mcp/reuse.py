"""Reuse sealed values and look up only unmapped fields in the parsed source blocks."""

from copy import deepcopy

from . import expressions, forms, review
from .evidence import matches_for
from .metadata import budget_scope, normalized
from .package import DocumentError


def brief(inputs, keys, original_rules):
    if (
        not isinstance(keys, list)
        or not 1 <= len(keys) <= 39
        or any(not isinstance(k, str) or k not in inputs for k in keys)
        or len(set(keys)) != len(keys)
    ):
        raise DocumentError("INVALID_VALUE", "간부보고에 사용할 확정 항목을 1~39개 선택하세요.")
    by_label = {inputs[k]["label"]: k for k in keys}
    label = "보고요약"
    while normalized(label) in {normalized(name) for name in by_label}:
        label += "문"
    lines = ["간부보고", "{" + label + "}", *(f"○ {name}   {{{name}}}" for name in by_label)]
    draft = forms.draft({"text": "\n".join(lines), "purpose": ""})
    mapping = {}
    for k, r in draft["rules"].items():
        src = by_label.get(r["label"])
        mapping[k] = src or "@summary"
        if src:
            r.update(original_rules[src])
            if r["kind"] == "name":
                r["kind"] = "text"
        else:
            r.update(
                instruction="선택한 확정 사실을 바탕으로 핵심 내용을 한 줄로 정리하세요.", limit=500
            )
    result = forms.publish(
        {
            "hwpx": draft["hwpx"],
            "sha256": draft["sha256"],
            "spans": draft["spans"],
            "spec": {"name": "간부보고", "version": 1, "rules": draft["rules"]},
            "forbid": [],
        }
    )
    return result["hwpx"], mapping


def change_rule(job, *, value, **params):
    previous = expressions.current(job, job["summary"]["output"]) if "summary" in job else None
    key = expressions.change(job, **params)
    if previous and previous["inputs"] != expressions.current(job, key)["inputs"]:
        value = None
    draft_summary(job, key, value)


def draft_summary(job, key, value=None):
    active = expressions.current(job, key)
    if value is None:
        value = expressions.compose(job, active, strict=False)
        # Never silently cut a proposed expression. The user can narrow its inputs.
        if len(value) > 500:
            value = ""
    review.review_field(
        job, key, {"value": value, "evidence": "", "reason": "", "fact_id": None}, confirm=False
    )


def derive(parent, snapshot_id, hwpx, mapping):
    review.authorize(parent, parent["template_id"], parent["version"], snapshot_id)
    inputs = {}
    for key, rule in review.field_rules(parent).items():
        item = parent["reviews"][key]
        if not item["value"] or expressions.current(parent, key):
            continue
        fact = next((f for f in matches_for(parent, key) if f["id"] == item["fact_id"]), None)
        inputs[key] = {
            "label": rule["label"],
            "fact": deepcopy(fact),
            **{
                k: item[k]
                for k in ("value", "evidence", "reason", "version", "fact_version", "confirmed_at")
            },
        }
    if not inputs:
        raise DocumentError("REVIEW_REQUIRED", "다른 양식에 연결할 확정 사실이 없습니다.")
    built_in = hwpx is None
    if built_in:
        hwpx, mapping = brief(inputs, mapping, review.field_rules(parent))
    child = review.create(parent["project_id"], None, hwpx)
    rules = review.field_rules(child)
    if (
        not isinstance(mapping, dict)
        or set(mapping) != set(rules)
        or any(
            not isinstance(k, str) or k not in ("", "@summary") and k not in inputs
            for k in mapping.values()
        )
        or list(mapping.values()).count("@summary") > 1
    ):
        raise DocumentError(
            "INVALID_VALUE", "확정값과 새 양식의 연결을 확인하세요. 요약은 한 변수에 연결할 수 있습니다."
        )
    if built_in or "@summary" not in mapping.values():
        inputs = {k: v for k, v in inputs.items() if k in mapping.values()}
    child["expires"] = parent["expires"]
    child["sources"] = deepcopy(parent["sources"])
    child["origin"] = {
        "job_id": parent["job_id"],
        "snapshot_id": snapshot_id,
        "template_id": parent["template_id"],
        "version": parent["version"],
        "inputs": inputs,
        "mapping": mapping,
    }
    originals = review.field_rules(parent)
    for key, src in mapping.items():
        if not src or src == "@summary":
            continue
        item = inputs[src]
        fact = item["fact"]
        if fact:
            child["facts"].append({**fact, "key": "custom." + key})
        edits = {
            "fact_id": fact["id"] if fact else None,
            **{k: item[k] for k in ("value", "evidence", "reason")},
        }
        # Only an unchanged field definition or the explicit brief selection inherits approval.
        original = originals[src]
        old_scope, new_scope = budget_scope(original["label"]), budget_scope(rules[key]["label"])
        if old_scope and new_scope and old_scope != new_scope:
            raise DocumentError(
                "INVALID_VALUE", "금액 범위가 다른 항목입니다. 새로 검토를 선택하세요.", [key]
            )
        same = original == rules[key]
        try:
            review.review_field(child, key, edits, confirm=built_in or same)
        except DocumentError as exc:
            if exc.code != "INVALID_VALUE":
                raise
            review.review_field(child, key, edits, confirm=False)
    child["metrics"]["manual"] = 0
    unbound = {k: rules[k] for k, src in mapping.items() if not src}
    child["metrics"].update(
        mapped=len(child["reviews"]),
        reused=sum(item["state"] == "confirmed" for item in child["reviews"].values()),
        rechecked=0,
        suggested=0,
    )
    if unbound:
        boundaries = [*originals.values(), *rules.values()]
        for src in child["sources"]:
            review.add_notices(child, src, unbound)
            for row in review.read_metadata(src, unbound, boundary_rules=boundaries):
                if len(child["facts"]) >= review.MAX_FACTS:
                    raise DocumentError(
                        "INVALID_VALUE", "후보가 너무 많습니다. 새 양식의 항목을 줄여 주세요."
                    )
                child["facts"].append(row)
        child["metrics"]["suggested"] = sum(bool(matches_for(child, k)) for k in unbound)
    if "@summary" in mapping.values():
        key = next(k for k, v in mapping.items() if v == "@summary")
        if rules[key]["kind"] != "text":
            raise DocumentError("INVALID_VALUE", "요약은 문자 변수에 연결하세요.", [key])
        selected = list(dict.fromkeys(v for v in mapping.values() if v in inputs)) or list(inputs)
        child["summary"] = {"output": key, "active": None, "versions": []}
        change_rule(child, limit=min(100, rules[key]["limit"]), inputs=selected, value=None)
    review.seal(child)
    return child
