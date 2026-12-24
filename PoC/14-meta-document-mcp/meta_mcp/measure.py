"""Offline aggregation of anonymous, non-overlapping observations for a single trial."""

import argparse
import json
import math
from pathlib import Path


def seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("측정값은 0 이상의 유한한 숫자로 입력하세요.")
    return value


def ratio(part, whole):
    return part / whole if whole > 0 else None


def group(rows):
    completed = [row for row in rows if row["completed"]]
    independent = sum(row.get("independent") is True for row in completed)
    return {
        "attempts": len(rows),
        "completed": len(completed),
        "incomplete": len(rows) - len(completed),
        "quality_pass": sum(row.get("quality_pass") is True for row in completed),
        "quality_unchecked": sum(row.get("quality_pass") is None for row in completed),
        "independent": independent,
        "independent_rate": ratio(independent, len(rows))
        if all(type(row.get("independent")) is bool for row in completed)
        else None,
        **{
            k: sum(seconds(row.get(k, 0)) for row in rows)
            for k in (
                "active_seconds",
                "wait_seconds",
                "edits",
                "failures",
                "model_calls",
                "context_runs",
                "model_failures",
                "name_changes",
                "condition_changes",
                "range_changes",
                "manual_additions",
                "removals",
                "reused",
                "mapped",
                "rechecked",
                "suggested",
            )
        },
    }


def summarize(rows, *, baseline=None, support=0, policy=None):
    seen = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("role") not in ("author", "writer")
            or row.get("method") not in ("rules", "rules_ai")
            or not isinstance(row.get("attempt_id"), str)
            or not row["attempt_id"]
            or type(row.get("completed")) is not bool
            or "active_seconds" not in row
            or "wait_seconds" not in row
        ):
            raise ValueError("양식 제작이나 문서 작성에서 받은 익명 기록을 선택하세요.")
        if row["attempt_id"] in seen:
            raise ValueError("같은 시도의 기록이 중복되었습니다. 마지막 기록만 선택하세요.")
        seen.add(row["attempt_id"])
    roles = {role: group([row for row in rows if row["role"] == role]) for role in ("author", "writer")}
    writers = roles["writer"]
    active = seconds(support) + sum(r["active_seconds"] for r in roles.values())
    costs = [row.get("cost_usd") for row in rows]
    per_output = None
    if costs and None not in costs:
        per_output = ratio(sum(map(seconds, costs)), writers["completed"])
    result = {
        "roles": roles,
        "team_active_seconds": active,
        "support_seconds": support,
        "rules_ai_attempts": sum(row["method"] == "rules_ai" for row in rows),
        "cost_per_document_usd": per_output,
        "saved_seconds": None,
        "saving_rate": None,
        "policy_seconds": None,
        "policy_rate": None,
    }
    if baseline is None:
        return result
    author, writer, extra, count = map(seconds, baseline)
    if (
        not count
        or writers["completed"] != count
        or not roles["author"]["completed"]
        or any(r["quality_pass"] != r["completed"] for r in roles.values())
    ):
        raise ValueError(
            "기존 방식과 같은 완성 문서 수, 두 역할의 완료 기록과 품질 통과를 먼저 확인하세요."
        )
    before = author + writer + extra
    saved = before - active
    result.update(saved_seconds=saved, saving_rate=ratio(saved, before))
    if policy is not None and saved > 0:
        confirmed = min(saved, seconds(policy))
        result.update(policy_seconds=confirmed, policy_rate=confirmed / saved)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="같은 조건의 한 시험 묶음만 집계합니다. 시간 단위는 초입니다."
    )
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument(
        "--baseline",
        type=float,
        nargs=4,
        metavar=("AUTHOR", "WRITER", "SUPPORT", "DOCUMENTS"),
        help="같은 난도와 품질을 확인한 기존 총괄·작성·지원 시간 및 완성 문서 수",
    )
    parser.add_argument(
        "--support", type=float, default=0, help="이번 시험의 추가 지원·교육 등 미포함 시간"
    )
    parser.add_argument("--policy", type=float, help="산출물로 확인한 추가 정책 검토 시간")
    args = parser.parse_args()
    try:
        report = summarize(
            [json.loads(p.read_text("utf-8")) for p in args.files],
            baseline=args.baseline,
            support=args.support,
            policy=args.policy,
        )
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
