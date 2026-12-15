"""Reproduce a reviewed HWPX over an actual stdio client, without the browser."""

import argparse
import asyncio
import base64
import builtins
import hashlib
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .connection import REF_FIELDS, load_connection


async def generate(path):
    data = load_connection(path)
    args = {k: data[k] for k in REF_FIELDS}
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "meta_mcp.server"],
        cwd=Path(__file__).resolve().parents[1],
        env={"METADOC_CONNECTION_FILE": str(path.resolve())},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        for tool in ("metadata_validate", "document_generate"):
            result = await session.call_tool(tool, args)
            if result.isError or not result.structuredContent:
                return None, (result.structuredContent or {"code": "INVALID_VALUE"})
        report = result.structuredContent
        resource = await session.read_resource(report["file_ref"])
        blob = base64.b64decode(resource.contents[0].blob, validate=True)
        if hashlib.sha256(blob).hexdigest() != report["output_sha256"]:
            return None, {"code": "OUTPUT_INVALID"}
        return blob, report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("connection", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        content, report = asyncio.run(generate(args.connection))
        if not content:
            parser.error(report["code"] + " · 작업을 확인하고 연결 파일을 다시 받으세요.")
        with args.output.open("xb") as file:
            file.write(content)
        print(
            f"완료 · 변수 {report['field_count']}개 · 삽입 {report['binding_count']}곳 · AI 호출 {report['model_calls']}회"
        )
    except FileExistsError:
        parser.error("새 파일 이름을 지정하세요.")
    except (ValueError, OSError, builtins.ExceptionGroup):
        parser.error("연결 파일과 저장 경로, 작업 기한을 확인하세요.")
