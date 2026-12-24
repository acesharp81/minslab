"""Normalize quoted credit settings for Docker and check the effective deployment before stopping."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

CREDIT_KEYS = (
    "OPENAI_CREDIT_GRANT_ID", "OPENAI_CREDIT_EXPIRES_AT", "OPENAI_CREDIT_BUDGET_USD",
    "OPENAI_CREDIT_MONTH_START_RENEWAL", "OPENAI_CREDIT_MONTH_END_RENEWAL",
    "OPENAI_CREDIT_MONTHLY_BUDGET_USD", "OPENAI_MONTHLY_CREDIT_FALLBACK_ENABLED",
    "OPENAI_REALTIME_CREDIT_ENABLED", "OPENAI_REALTIME_CREDIT_MODEL",
    "OPENAI_REALTIME_CREDIT_MONTHLY_LIMIT_USD", "OPENAI_REALTIME_CREDIT_PROTECTED_USD",
)


def normalize(lines: list[str]) -> list[str]:
    output = []
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key in CREDIT_KEYS:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            line = key + "=" + value
        output.append(line)
    return output


def changes(lines: list[str], active: list[str]) -> list[str]:
    def mapping(entries):
        return dict(line.split("=", 1) for line in entries if "=" in line)
    old, new = mapping(active), mapping(lines)
    return [key for key in CREDIT_KEYS if old.get(key, "") != new.get(key, "")]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("name")
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    lines = normalize(args.file.read_text().splitlines())
    ids = subprocess.check_output(["docker", "ps", "-aq", "--filter", "name=^/" + args.name + "$"], text=True)
    if ids.strip():
        active = json.loads(subprocess.check_output(
            ["docker", "inspect", "-f", "{{json .Config.Env}}", args.name]))
        diff = changes(lines, active)
        if diff:
            raise SystemExit("월 크레딧 설정 불일치로 교체 전 중단 " + ", ".join(diff))
    args.file.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
