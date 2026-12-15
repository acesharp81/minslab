"""Local stdio entry point. The public web server never registers these tools."""

import asyncio
import json
import os
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

from .budget import DEFAULT_MODEL, Gateway, settings
from .connection import Connection
from .operations import TOOLS
from .package import DocumentError
from .sample import sample_metadata

connection = Connection(os.environ.get("METADOC_CONNECTION_FILE"))


class DocumentServer(FastMCP):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.document_handlers = {}

    def document_tool(self, fn):
        self.document_handlers[fn.__name__] = fn
        self.add_tool(fn)
        return fn

    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            if tool.name in TOOLS:
                tool.inputSchema["additionalProperties"] = False
        return tools

    async def call_tool(self, name, arguments):
        # Check the unmodified argument object before any SDK coercion or filtering.
        if name not in TOOLS:
            return await super().call_tool(name, arguments)
        try:
            if arguments.keys() != TOOLS[name]:
                raise DocumentError("INVALID_VALUE", "도구에 정의된 인자만 보내세요.")
            return await asyncio.to_thread(self.document_handlers[name], **arguments)
        except DocumentError as exc:
            data = exc.response()
            if name == "metadata_validate":
                data["violations"] = [{"code": exc.code, "fields": exc.fields}]
            return CallToolResult(
                isError=True,
                structuredContent=data,
                content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
            )


mcp = DocumentServer("메타문서MCP", instructions="연결된 작업 참조 " + json.dumps(connection.refs))


@mcp.document_tool
def template_get(template_id: str, version: int) -> dict[str, Any]:
    """연결한 서식의 변수와 조건, 등록 자료 참조를 확인합니다."""
    return connection.request("template_get", locals())


@mcp.document_tool
def metadata_extract(job_id: str, source_refs: list[str], field_ids: list[str]) -> dict[str, Any]:
    """선택한 자료에서 등록 시 찾은 후보, 근거 위치, 누락과 상충을 확인합니다."""
    return connection.request("metadata_extract", locals())


@mcp.document_tool
def metadata_validate(job_id: str, template_id: str, version: int, snapshot_id: str) -> dict[str, Any]:
    """서버의 확정본을 검증하고 위반 항목을 돌려줍니다."""
    return connection.request("metadata_validate", locals())


@mcp.document_tool
def document_generate(job_id: str, template_id: str, version: int, snapshot_id: str) -> dict[str, Any]:
    """확정한 HWPX를 생성합니다. 같은 세션에서 file_ref 리소스를 읽으세요."""
    return connection.generate(locals())


@mcp.resource("metadoc://output/{ref}", mime_type="application/hwp+zip")
async def reviewed_document(ref: str) -> bytes:
    """현재 세션에서 생성한 결과를 권한 재검사 후 제공합니다."""
    return await asyncio.to_thread(connection.read, ref)


@mcp.tool()
def list_models() -> dict[str, Any]:
    """모델과 프로젝트 공용 잔여 한도를 조회합니다. 모델을 호출하지 않습니다."""
    with httpx.Client(trust_env=False) as client:
        return Gateway(settings(), client).models()


@mcp.tool()
def analyze_sample(model: str = DEFAULT_MODEL) -> dict[str, Any]:
    """내장된 가상의 도서관 공지를 OpenAI로 분석합니다. 공용 토큰 또는 크레딧을 사용합니다."""
    with httpx.Client(trust_env=False) as client:
        return sample_metadata(model, Gateway(settings(), client))


if __name__ == "__main__":
    mcp.run(transport="stdio")
