"""Exact ASGI routes for the public archive, dedicated Dots ingress and administrator."""

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, quote_from_bytes

from pydantic import ValidationError

import dot_insight
import dot_store as store
import shared_gpt as gpt

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "dot"
VENDOR = ROOT / "PoC/12-epub-reader/web/vendor"
TOKEN = ROOT / "data/.dot-report-token"
API = "/api/v1/dot"
ADMIN = "/api/admin/dot"
RID = r"r_[a-f0-9]{32}"
MAX_BYTES = 800000
RATE = {}
LOG = logging.getLogger(__name__)
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' https:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


def handles(path):
    return any(path == p or path.startswith(p + "/") for p in (API, ADMIN, "/dot", "/admin/dot"))


def limit(scope, name, cap):
    minute = int(time.monotonic() // 60)
    ip = (scope.get("client") or ("local",))[0]
    if len(RATE) > 4096:
        for k in list(RATE):
            if RATE[k][0] != minute:
                del RATE[k]
    key = (name, ip)
    last, n = RATE.get(key, (minute, 0))
    RATE[key] = minute, n + 1 if last == minute else 1
    if RATE[key][1] > cap:
        raise store.Failure(429, "rate_limited")


def check_sender(headers):
    key = os.getenv("DOT_REPORT_TOKEN")
    if not key:
        try:
            key = TOKEN.read_text().strip()
        except OSError:
            raise store.Failure(503, "ingress_unavailable") from None
    if len(key) < 32 or not hmac.compare_digest(
        headers.get(b"authorization", b""), ("Bearer " + key).encode()
    ):
        raise store.Failure(401, "invalid_token")


def rotate():
    if os.getenv("DOT_REPORT_TOKEN"):
        raise store.Failure(409, "environment_managed")
    token = secrets.token_urlsafe(48)
    temp = TOKEN.with_suffix("." + uuid.uuid4().hex)
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(token + "\n")
    temp.replace(TOKEN)
    return {"token": token}


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate_key")
    return dict(pairs)


async def read(receive, headers):
    if headers.get(b"content-type", b"").lower().split(b";")[0].strip() != b"application/json":
        raise store.Failure(415, "json_required")
    content = bytearray()
    while True:
        msg = await receive()
        if msg["type"] == "http.disconnect":
            raise store.Failure(400, "disconnected")
        content.extend(msg.get("body", b""))
        if len(content) > MAX_BYTES:
            raise store.Failure(413, "body_too_large")
        if not msg.get("more_body"):
            break
    return parse_json(content)


def parse_json(content):
    try:
        data = json.loads(
            content.decode(),
            object_pairs_hook=unique,
            parse_constant=lambda x: (_ for _ in ()).throw(ValueError()),
        )
        if not isinstance(data, dict) or b"\\u0000" in content:
            raise ValueError()
        json.dumps(data, ensure_ascii=False).encode()
        return data
    except (ValueError, RecursionError):
        raise store.Failure(400, "invalid_json") from None


async def dispatch(scope, receive, admin, api_key, req):
    path = scope["path"].rstrip("/")
    method = scope["method"]
    headers = dict(scope.get("headers", []))
    get = method in ("GET", "HEAD")
    private = path == ADMIN or path.startswith(ADMIN + "/")
    if private and not admin:
        raise store.Failure(401, "admin_required")
    if not get and (private or path == API + "/insights"):
        origin = headers.get(b"origin")
        if (
            headers.get(b"x-dot-request") != b"1"
            or headers.get(b"sec-fetch-site", b"same-origin") != b"same-origin"
            or origin
            and origin != b"https://" + headers.get(b"host", b"")
        ):
            raise store.Failure(403, "origin_required")
    prefix = ADMIN if private else API
    if private and path == ADMIN + "/drive/qr.svg" and get:
        import dot_drive

        try:
            svg = await asyncio.to_thread(dot_drive.folder_qr)
        except dot_drive.Problem as exc:
            raise store.Failure(404, exc.code) from None
        return 200, svg, [(b"content-type", b"image/svg+xml")]
    if private and path == ADMIN + "/drive" and (get or method == "POST"):
        import dot_drive

        if get:
            return 200, await asyncio.to_thread(dot_drive.status), []
        try:
            settings = await read(receive, headers)
            return 200, await asyncio.to_thread(dot_drive.configure, settings), []
        except dot_drive.Problem as exc:
            raise store.Failure(422, exc.code) from None
    if get:
        if path == API + "/schema":
            return 200, store.Report.model_json_schema(), []
        if path == "/dot/integration":
            return (
                200,
                (ROOT / "docs/dots-api.md").read_bytes(),
                [(b"content-type", b"text/plain; charset=utf-8")],
            )
        if path in ("/admin/dot", "/dot") or re.fullmatch("/dot/reports/" + RID, path):
            if path == "/admin/dot" and not admin:
                query = scope.get("query_string", b"")
                target = b"/admin?next=/admin/dot"
                if query:
                    target += b"%3F" + quote_from_bytes(query, safe="").encode("ascii")
                return 303, b"", [(b"location", target)]
            if path.startswith("/dot/reports/"):
                await asyncio.to_thread(store.check_visible, path.split("/")[-1])
            page = "admin.html" if path == "/admin/dot" else "index.html"
            return 200, (WEB / page).read_bytes(), [(b"content-type", b"text/html; charset=utf-8")]
        if path in (
            "/dot/assets/app.js",
            "/dot/assets/admin.js",
            "/dot/assets/render.js",
            "/dot/assets/magazine.js",
            "/dot/assets/magazine.css",
            "/dot/assets/marked.js",
            "/dot/assets/purify.min.js",
            "/dot/assets/style.css",
        ):
            name = path.rsplit("/", 1)[-1]
            folder = VENDOR if name in ("marked.js", "purify.min.js") else WEB
            mime = b"text/css" if name.endswith("css") else b"text/javascript"
            return 200, (folder / name).read_bytes(), [(b"content-type", mime + b"; charset=utf-8")]
        if path == ADMIN + "/models":
            return 200, await asyncio.to_thread(gpt.gateway, "admin", "/models?detail=true"), []
        if path == API + "/models":
            return 200, await asyncio.to_thread(gpt.options, {"exp": None} if admin else None, "dot"), []
        args = unique(parse_qsl(scope.get("query_string", b"").decode(), max_num_fields=20))
        if path == prefix + "/reports":
            for k in ("page", "size"):
                if k in args:
                    args[k] = int(args[k])
            filters = store.Filters.model_validate(args)
            listing = await asyncio.to_thread(store.listing, filters, private)
            if private:
                listing["token_from_env"] = bool(os.getenv("DOT_REPORT_TOKEN"))
            return 200, listing, []
        if path == prefix + "/categories":

            def categories():
                with store.connection() as db:
                    return {"categories": store.categories(db, private)}

            return 200, await asyncio.to_thread(categories), []
        if re.fullmatch(prefix + "/reports/" + RID, path):
            if set(args) - ({"version"} if private else set()):
                raise store.Failure(422, "invalid_parameters")
            version = int(args["version"]) if "version" in args else None
            return 200, await asyncio.to_thread(store.detail, path.split("/")[-1], private, version), []
    replace = method == "PUT" and re.fullmatch(API + r"/reports/([^/]+)", path)
    if replace or (method == "POST" and path == API + "/reports"):
        limit(scope, "ingress", 90)
        check_sender(headers)
        report = store.Report.model_validate(await read(receive, headers))
        if replace and replace[1] != report.report_key:
            raise store.Failure(409, "report_identity_mismatch")
        data = await asyncio.to_thread(store.receive, report, req, replace_existing=bool(replace))
        return 201 if data["result"] == "created" else 200, data, []
    if method == "POST":
        if path == API + "/insights":
            limit(scope, "analysis", 10)
            q = dot_insight.Question.model_validate(await read(receive, headers))
            return 200, await dot_insight.analyze(q, admin, api_key), []
        if private:
            body = await read(receive, headers)
            if path == ADMIN + "/models":
                return 200, await asyncio.to_thread(gpt.publish, body, api_key), []
            if path == ADMIN + "/rotate-token" and body == {"rotate": True}:
                return 200, await asyncio.to_thread(rotate), []
            if path == ADMIN + "/categories":
                return (
                    200,
                    await asyncio.to_thread(store.save_category, store.Category.model_validate(body), req),
                    [],
                )
            if re.fullmatch(ADMIN + "/reports/" + RID, path):
                action = store.Action.model_validate(body)
                return 200, await asyncio.to_thread(store.update, path.split("/")[-1], action, req), []
    if path in (
        API + "/reports",
        API + "/categories",
        API + "/insights",
        ADMIN + "/reports",
        ADMIN + "/models",
        ADMIN + "/categories",
        API + "/models",
        "/dot",
        "/admin/dot",
    ) or re.fullmatch(prefix + "/reports/" + RID, path):
        raise store.Failure(405, "method_not_allowed")
    raise store.Failure(404, "not_found")


async def app(scope, receive, send, admin, api_key):
    req = uuid.uuid4().hex
    headers = [
        (b"cache-control", b"private, no-store"),
        (b"vary", b"Cookie"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"content-security-policy", CSP.encode()),
        (b"x-request-id", req.encode()),
    ]
    try:
        status, data, extra = await dispatch(scope, receive, admin, api_key, req)
        headers.extend(extra)
    except store.Failure as exc:
        status, data = exc.status, {"error": exc.code}
    except ValidationError as exc:
        field = exc.errors(include_input=False, include_context=False)[0]["loc"]
        status, data = 422, {"error": "invalid_fields", "field": ".".join(map(str, field)) or "report"}
    except (ValueError, OverflowError):
        status, data = 422, {"error": "invalid_parameters"}
    except gpt.Unavailable as exc:
        status, data = exc.status, {"error": str(exc)}
    except (OSError, sqlite3.Error):
        LOG.error("Dot storage unavailable request=%s", req)
        status, data = 503, {"error": "storage_unavailable"}
    if status == 429:
        headers.append((b"retry-after", b"60"))
    if status >= 400:
        data["request_id"] = req
        if (scope["method"] == "POST" and scope["path"].rstrip("/") == API + "/reports") or (
            scope["method"] == "PUT" and scope["path"].startswith(API + "/reports/")
        ):
            LOG.warning("Dot ingress request=%s http=%s code=%s", req, status, data["error"])
            if status not in (401, 429, 503):
                try:
                    await asyncio.to_thread(store.fail_log, req, data["error"])
                except (OSError, sqlite3.Error):
                    pass
    if not isinstance(data, bytes):
        headers.append((b"content-type", b"application/json; charset=utf-8"))
        data = json.dumps(data, ensure_ascii=False).encode()
    headers.append((b"content-length", str(len(data)).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": data if scope["method"] != "HEAD" else b""})
