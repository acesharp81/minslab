"""Same-origin boundary for the independently running HOME PoC."""
import asyncio
import hashlib
import logging
import hmac
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from poc10_pause import home_paused, paused_asset

logger = logging.getLogger(__name__)

PREFIX = "/poc/home"
# HTTPX otherwise reloads CA certificates synchronously for every asset/API
# request, blocking the ASGI event loop during a page's parallel downloads.
# Preserve HTTPX's verified TLS and environment trust settings; only reuse
# the immutable context, not clients/cookies/admin credentials.
_UPSTREAM_TLS_CONTEXT = httpx.create_ssl_context()


def internal_secret():
    value = os.environ.get("POC10_INTERNAL_SECRET", "")
    if value:
        return value
    path = Path(__file__).parent / "PoC" / "10-home" / ".env"
    if path.is_file():
        for line in path.read_text().splitlines():
            if line.startswith("POC10_INTERNAL_SECRET="):
                return line.split("=", 1)[1].strip().strip("\"'")
    return ""


async def proxy_home(scope, receive, send, upstream, is_admin=False):
    path, method = scope["path"], scope.get("method", "GET").upper()
    incoming = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}

    async def error(status, message, extra=None):
        data = json.dumps({"detail": message}, ensure_ascii=False).encode()
        headers = [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(data)).encode()), (b"cache-control", b"no-store")]
        headers.extend(extra or [])
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": b"" if method == "HEAD" else data})

    if home_paused():
        if method not in {"GET", "HEAD"}:
            return await error(503, "데이터 수집과 변경을 일시 중단했습니다. 기존 자료는 조회할 수 있습니다.")
        asset = paused_asset(path)
        if asset:
            mime, data = asset
            await send({"type": "http.response.start", "status": 200, "headers": [
                (b"content-type", mime), (b"content-length", str(len(data)).encode()),
                (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
            ]})
            await send({"type": "http.response.body", "body": b"" if method == "HEAD" else data})
            return

    slice_start = path == PREFIX + "/api/project-collection/slices/start"
    if slice_start and method != "POST":
        return await error(405, "method not allowed", [(b"allow", b"POST")])
    admin_write = method == "POST" and (slice_start or path in {PREFIX + "/api/admin/policy-information", PREFIX + "/api/admin/refresh", PREFIX + "/api/admin/evidence-bridge", PREFIX + "/api/admin/stage-evidence", PREFIX + "/api/admin/stage-evidence/refresh", PREFIX + "/api/admin/project-collection/assessment"} or path.startswith(PREFIX + "/api/admin/mappings/")
                                        or path.startswith(PREFIX + "/api/admin/targets/")
                                        or re.fullmatch(r"/poc/home/api/admin/program-information/[^/]+", path)
                                        or re.fullmatch(r"/poc/home/api/admin/project-information/[^/]+", path)
                                        or re.fullmatch(r"/poc/home/api/admin/publication-reviews/[^/]+", path)
                                        or re.fullmatch(r"/poc/home/api/admin/ai-agents/(algorithm|collection|officer)/(settings|runs)", path)
                                        or re.fullmatch(r"/poc/home/api/admin/ai-collection/(settings|runs|runs/[^/]+/stop)", path)
                                        or re.fullmatch(r"/poc/home/api/admin/programs/[^/]+/policy", path)
                                        or re.fullmatch(r"/poc/home/api/admin/projects/[^/]+/program", path))
    if method not in {"GET", "HEAD"} and not admin_write:
        return await error(405, "method not allowed", [(b"allow", b"GET, HEAD")])
    if admin_write:
        if not is_admin:
            return await error(401, "MinsLab 관리자 로그인이 필요합니다.")
        origin = urlparse(incoming.get("origin", ""))
        if origin.netloc != incoming.get("host") or origin.scheme not in {"http", "https"}:
            return await error(403, "같은 사이트에서 요청해야 합니다.")
    secret = internal_secret()
    headers = {"accept": incoming.get("accept", "*/*"),
               "accept-encoding": incoming.get("accept-encoding", "identity")}
    if method in {"GET", "HEAD"}:
        for name in ("if-none-match", "if-modified-since"):
            if incoming.get(name):
                headers[name] = incoming[name]
    if incoming.get("content-type"):
        headers["content-type"] = incoming["content-type"]
    # Never forward the incoming signature or parent/other PoC cookies.
    if is_admin and secret:
        stamp = str(int(time.time()))
        signature = hmac.new(secret.encode(), f"{stamp}:{method}:{path}".encode(), hashlib.sha256).hexdigest()
        headers["x-home-admin"] = f"{stamp}:{signature}"
    if admin_write and not secret:
        return await error(503, "HOME 내부 인증 설정이 필요합니다.")
    body = bytearray()
    if admin_write:
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > (65_536 if (path.startswith(PREFIX + "/api/admin/targets/") or path == PREFIX + "/api/admin/policy-information" or path.startswith(PREFIX + "/api/admin/program-information/") or path.startswith(PREFIX + "/api/admin/project-information/")) else 16_384):
                return await error(413, "request body too large")
            if not message.get("more_body"):
                break
    query = scope.get("query_string", b"").decode("ascii", errors="ignore")
    url = upstream.rstrip("/") + path + ("?" + query if query else "")
    started = time.monotonic()
    retryable_read = method in {"GET", "HEAD"} and path.startswith(PREFIX + "/api/")
    for attempt in range(2 if retryable_read else 1):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30 if attempt == 0 else 5, connect=3, pool=3), follow_redirects=False, verify=_UPSTREAM_TLS_CONTEXT) as client:
                # Preserve the negotiated wire representation. response.content
                # transparently decompresses, undoing HOME's gzip before the WAN.
                async with client.stream(method, url, headers=headers, content=bytes(body)) as response:
                    buffered = response.is_stream_consumed
                    payload = b"" if method == "HEAD" else response.content if buffered else b"".join([part async for part in response.aiter_raw()])
                    output_headers = [(k.encode(), v.encode("latin1")) for k, v in response.headers.items()
                                      if k.lower() in {"content-type", "cache-control", "location", "content-disposition", "content-security-policy", "x-frame-options", "referrer-policy", "content-encoding", "vary", "etag", "last-modified", "x-home-cache"}]
                    if buffered and method != "HEAD":
                        # Custom/in-memory transports may already have decoded the body.
                        output_headers = [(k,v) for k,v in output_headers if k != b"content-encoding"]
                    length = response.headers.get("content-length", "0") if method == "HEAD" else str(len(payload))
                    if response.status_code != 304:
                        output_headers.append((b"content-length", length.encode()))
                    output_headers.append((b"x-content-type-options", b"nosniff"))
            await send({"type": "http.response.start", "status": response.status_code, "headers": output_headers})
            await send({"type": "http.response.body", "body": payload})
            return
        except httpx.RequestError as exc:
            # Log path/type/timing only: queries, credentials and upstream bodies
            # never enter diagnostics. POST is never replayed after a timeout.
            logger.warning("HOME upstream failure path=%s method=%s type=%s elapsed_ms=%d attempt=%d",
                           path, method, type(exc).__name__, int((time.monotonic()-started)*1000), attempt+1)
            transient = isinstance(exc, (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError))
            if retryable_read and attempt == 0 and transient:
                await asyncio.sleep(0.15)
                continue
            return await error(503, "HOME 데이터 서비스에 잠시 연결할 수 없습니다.")
