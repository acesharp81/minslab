"""Document workflows with local processing and optional administrator trials."""

import asyncio
import json
import sqlite3
import threading
import time

import httpx

from . import assistance, forms
from .budget import ROOT, Gateway, settings
from .demo import example, fixture, kit, verification_zip
from .document import render
from .evidence import SAMPLES
from .package import DocumentError, unique_keys
from .workspace import ACTIONS, Workspace, catalog

ASSETS = {
    "/assist.js": ("assist.js", "text/javascript"),
    "/assist.css": ("assist.css", "text/css"),
    "/check.html": ("check.html", "text/html"),
    "/check.js": ("check.js", "text/javascript"),
    "/check.css": ("check.css", "text/css"),
    "/": ("index.html", "text/html"),
    "/builder.html": ("builder.html", "text/html"),
    "/builder.js": ("builder.js", "text/javascript"),
    "/builder.css": ("builder.css", "text/css"),
    "/library.js": ("library.js", "text/javascript"),
    "/fill.html": ("fill.html", "text/html"),
    "/work.css": ("work.css", "text/css"),
    "/work.js": ("work.js", "text/javascript"),
    "/trial.js": ("trial.js", "text/javascript"),
    "/reuse.js": ("reuse.js", "text/javascript"),
    "/styles.css": ("styles.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/models.html": ("models.html", "text/html"),
    "/editor.js": ("editor.js", "text/javascript"),
    "/editor.css": ("editor.css", "text/css"),
}
DOWNLOADS = {"/demo/" + name: name for name in ("A-template.hwpx", "B-source.hwpx", "C-result.hwpx")}
HWPX = "application/hwp+zip"
_lock = threading.Lock()
_cached = b""
_expires = 0.0
workspace = Workspace()


def model_snapshot() -> bytes:
    global _cached, _expires
    with _lock:
        if time.monotonic() >= _expires:
            with httpx.Client(trust_env=False) as client:
                data = Gateway(settings(), client).models()
            _cached = json.dumps(data, ensure_ascii=False).encode()
            _expires = time.monotonic() + 15
        return _cached


_render_slot = threading.BoundedSemaphore(1)


def render_example(raw):
    params = json.loads(raw, object_pairs_hook=unique_keys)
    if not isinstance(params, dict) or params.keys() - {"sha256", "version", "selection", "values"}:
        raise DocumentError("INVALID_VALUE", "합성 예제의 입력값만 허용합니다.")
    version = params.get("version")
    if type(version) is not int or version not in (1, 2):
        raise DocumentError("VERSION_MISMATCH", "예제 버전을 다시 선택하세요.")
    if not _render_slot.acquire(blocking=False):
        raise DocumentError("BUSY", "다른 시험본을 만드는 중입니다. 잠시 후 다시 시도하세요.")
    try:
        source, _ = example(version)
        return render(
            source, params.get("values"), params.get("sha256"), selection=params.get("selection")
        )
    finally:
        _render_slot.release()


async def read_input(scope, receive, limit=16384):
    headers = dict(scope.get("headers", []))
    if headers.get(b"content-type", b"").split(b";")[0] != b"application/json":
        raise DocumentError("INVALID_VALUE", "JSON만 허용합니다.")
    body = bytearray()
    while True:
        msg = await receive()
        if msg["type"] != "http.request":
            raise DocumentError("INVALID_VALUE", "요청이 중단되었습니다.")
        body.extend(msg.get("body", b""))
        if len(body) > limit:
            raise DocumentError("INVALID_VALUE", "입력 크기가 너무 큽니다.")
        if not msg.get("more_body"):
            return bytes(body)


async def housekeeping():
    while True:
        try:
            await asyncio.to_thread(workspace.expire)
        except (sqlite3.Error, OSError):
            pass
        await asyncio.sleep(300)


async def local_app(scope, receive, send):
    """Explicit loopback-only entry for optional suggestions on built-in examples."""
    headers = dict(scope.get("headers", []))
    host = headers.get(b"host", b"").split(b":")[0]
    local = (scope.get("client") or ("",))[0] == "127.0.0.1" and host in (b"localhost", b"127.0.0.1")
    await app(scope, receive, send, allow_ai=local)


async def app(scope, receive, send, *, allow_ai=False, admin=None):
    if scope["type"] == "lifespan":
        cleanup = None
        while True:
            event = await receive()
            if event["type"] == "lifespan.startup":
                cleanup = asyncio.create_task(housekeeping())
            elif cleanup:
                cleanup.cancel()
            await send({"type": event["type"] + ".complete"})
            if event["type"] == "lifespan.shutdown":
                return
    if scope["type"] != "http":
        await send({"type": "websocket.close"})
        return
    path, method = scope["path"], scope["method"]
    status, mime = 200, "text/plain"
    headers = [
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
        (
            b"content-security-policy",
            b"default-src 'self'; frame-ancestors 'self'; base-uri 'none'; object-src 'none'",
        ),
    ]
    download = None
    action = path.removeprefix("/api/work/") if path.startswith("/api/work/") else ""
    form_path = path in (
        "/api/forms/inspect",
        "/api/forms/publish",
        "/api/forms/context",
        "/api/forms/assist",
    )
    if (form_path or path == "/api/demo/render" or action in ACTIONS) and method == "POST":
        try:
            if path.endswith("/assist") and not admin:
                raise DocumentError("ACCESS_DENIED", "홈페이지 관리자 로그인이 필요합니다.")
            limit = (
                forms.MAX_REQUEST
                if form_path or action == "reuse"
                else 1410000
                if action in ("register", "custom")
                else 16384
            )
            raw = await read_input(scope, receive, limit)
            if form_path:
                params = json.loads(raw, object_pairs_hook=unique_keys)
                if path == "/api/forms/assist":
                    result = await asyncio.to_thread(assistance.run, workspace, admin, params)
                else:
                    result = await asyncio.to_thread(forms.run, path.split("/")[-1], params)
                body, mime = json.dumps(result, ensure_ascii=False).encode(), "application/json"
            elif action:
                params = json.loads(raw, object_pairs_hook=unique_keys)
                token = dict(scope["headers"]).get(b"x-meta-token", b"").decode("ascii")
                response = await asyncio.to_thread(
                    workspace.execute, action, params, token, allow_ai=allow_ai, admin=admin
                )
                if action != "generate":
                    body, mime = json.dumps(response, ensure_ascii=False).encode(), "application/json"
            else:
                response = await asyncio.to_thread(render_example, raw)
            if not form_path and (not action or action == "generate"):
                body, report = response
                mime, download = HWPX, "MetaDoc-reviewed.hwpx" if action else "MetaDoc-trial.hwpx"
                headers.append((b"x-metadoc-report", json.dumps(report).encode()))
        except DocumentError as exc:
            status = {
                "BUSY": 429,
                "ACCESS_DENIED": 403,
                "VERSION_MISMATCH": 409,
                "AMBIGUOUS_BINDING": 409,
            }.get(exc.code, 422)
            body, mime = json.dumps(exc.response()).encode(), "application/json"
        except (sqlite3.Error, OSError):
            status, body, mime = 503, b'{"ok":false,"code":"BUSY"}', "application/json"
        except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError):
            status, body, mime = 400, b'{"ok":false,"code":"INVALID_VALUE"}', "application/json"
    elif method not in {"GET", "HEAD"}:
        status, body = 405, b"Method Not Allowed"
        headers.append((b"allow", b"GET, HEAD"))
    elif path in ASSETS:
        filename, mime = ASSETS[path]
        body = await asyncio.to_thread((ROOT / "web" / filename).read_bytes)
    elif path == "/api/work/catalog":
        options = {
            **catalog(allow_ai or bool(admin)),
            "practice_ai": bool(admin),
            "practice": assistance.PRACTICE,
        }
        body, mime = json.dumps(options, ensure_ascii=False).encode(), "application/json"
    elif path in ("/api/demo", "/api/demo/v2"):
        _, data = await asyncio.to_thread(example, 2 if path.endswith("/v2") else 1)
        body, mime = json.dumps(data, ensure_ascii=False).encode(), "application/json"
    elif path in DOWNLOADS:
        download = DOWNLOADS[path]
        body, mime = (await asyncio.to_thread(kit))[download], HWPX
    elif path == "/demo/project-source.hwpx":
        body = await asyncio.to_thread(fixture, SAMPLES["project"]["lines"])
        download, mime = "project-source.hwpx", HWPX
    elif path == "/demo/training-source.hwpx":
        body = await asyncio.to_thread(fixture, SAMPLES["training"]["lines"])
        download, mime = "training-source.hwpx", HWPX
    elif path == "/demo/project-form.hwpx":
        body = await asyncio.to_thread(forms.example_form)
        download, mime = "project-form.hwpx", HWPX
    elif path == "/demo/verification.zip":
        body, mime = await asyncio.to_thread(verification_zip), "application/zip"
        download = "MetaDoc-Hancom-check.zip"
    elif path == "/api/models":
        body, mime = await asyncio.to_thread(model_snapshot), "application/json"
    elif path == "/health":
        body, mime = b'{"status":"ok","project":"poc14"}', "application/json"
    else:
        status, body = 404, b"Not Found"
    if download:
        headers.append((b"content-disposition", f'attachment; filename="{download}"'.encode()))
    headers.extend(
        [
            (b"content-type", (mime if download else mime + "; charset=utf-8").encode()),
            (b"content-length", str(len(body)).encode()),
        ]
    )
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": b"" if method == "HEAD" else body})
