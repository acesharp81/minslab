"""Offline entry point for manual template trials. No server or API keys required."""

import argparse
import json
import sys
from pathlib import Path

from .document import inspect_template, render
from .package import MAX_BYTES, DocumentError, unique_keys


def execute(args):
    if args.action == "demo":
        from .demo import kit

        files = kit()
        args.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name, content in files.items():
            (args.directory / name).write_bytes(content)
        return {"ok": True, "files": list(files)}
    with args.template.open("rb") as f:
        source = f.read(MAX_BYTES + 1)
    if args.action == "inspect":
        info = inspect_template(source)
        return {"ok": True, **info, "values": dict.fromkeys(info["fields"], "")}
    reviewed = json.loads(args.reviewed.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    if not isinstance(reviewed, dict):
        raise DocumentError("INVALID_VALUE", "JSON 객체가 필요합니다.")
    result, report = render(
        source,
        reviewed.get("values"),
        reviewed.get("sha256"),
        selection=reviewed.get("selection"),
        forbidden=args.forbid,
    )
    if args.output.suffix.lower() != ".hwpx":
        raise DocumentError("INVALID_VALUE", "출력 파일은 .hwpx로 지정하세요.")
    with args.output.open("xb") as out:
        out.write(result)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="메타문서MCP · 합성 서식 시험")
    cmds = parser.add_subparsers(dest="action", required=True)
    cmds.add_parser("demo").add_argument("directory", type=Path)
    cmds.add_parser("inspect").add_argument("template", type=Path)
    build = cmds.add_parser("render")
    build.add_argument("template", type=Path)
    build.add_argument("reviewed", type=Path)
    build.add_argument("output", type=Path)
    build.add_argument(
        "--forbid", action="append", default=[], help="출력에서 금지할 이전 문구. 여러 번 지정 가능"
    )
    try:
        result = execute(parser.parse_args(argv))
    except DocumentError as exc:
        result = exc.response()
    except FileExistsError:
        result = {
            "ok": False,
            "code": "OUTPUT_EXISTS",
            "message": "기존 파일 또는 폴더는 덮어쓰지 않습니다.",
        }
    except (OSError, UnicodeError, json.JSONDecodeError):
        result = {
            "ok": False,
            "code": "INVALID_VALUE",
            "message": "입력 형식과 읽기·쓰기 권한을 확인하세요.",
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
