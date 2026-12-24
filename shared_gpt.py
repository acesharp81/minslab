"""Server-side GPT client shared by home and Dot. Never persist prompts or keys in the outbox."""

import asyncio
import json
import math
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

DATA = Path(__file__).resolve().parent / "data"
GATEWAY = "http://127.0.0.1:18071/internal/v2"
ORDER = ("daily_mini", "daily_main", "light_luna", "light_terra", "standard_astra")
PREFIX = {"light_luna": "경량 · ", "light_terra": "경량 · ", "standard_astra": "일반 · "}
_quota_lock = threading.Lock()
_quota_cache = None
_quota_changed = 0


class Unavailable(RuntimeError):
    def __init__(self, status=503):
        self.status = status
        super().__init__(
            {
                409: "공용 한도 또는 모델 설정이 변경됐습니다. 새로고침 후 확인해 주세요.",
                422: "모델 설정과 검증 항목을 확인해 주세요.",
            }.get(status, "공용 모델 원장을 확인할 수 없습니다.")
        )


def gateway(project, path, body=None):
    try:
        key = (
            os.getenv("MINSLAB_GPT_" + project.upper())
            or (DATA / (".minslab-gpt-" + project)).read_text().strip()
        )
        with httpx.Client(timeout=8, trust_env=False) as client:
            response = client.request(
                "GET" if body is None else "POST",
                GATEWAY + path,
                headers={"x-minslab-project": project, "x-minslab-gpt-token": key},
                json=body,
            )
        if (
            path == "/budget/settle"
            and response.status_code == 404
            and body.get("outcome") == "rejected"
            and response.json().get("detail") == "unknown_event"
        ):
            # Only an undispatched request can be released after a reservation timeout.
            return {"settled": True}
        if response.status_code != 200:
            raise Unavailable(response.status_code if response.status_code in (409, 422) else 503)
        return response.json()
    except (OSError, ValueError, httpx.HTTPError):
        raise Unavailable() from None


def catalog(project):
    policy = gateway(project, "/models")
    if set(policy.get("roles", {})) != set(ORDER):
        raise Unavailable()
    return policy


def _public_quotas(policy, now):
    """Allow only the three shared balances and their reset times out of the internal snapshot."""
    roles = policy["roles"]
    majors = {
        re.match(r"gpt-(\d+)", roles[role]["model"])[1]
        for role in PREFIX
        if re.match(r"gpt-(\d+)", roles[role]["model"])
    }
    credit = f"GPT {next(iter(majors))}.x" if len(majors) == 1 else "GPT 공용"
    labels = {
        "mini": roles["daily_mini"]["label"].replace("GPT-", "GPT ", 1),
        "main": roles["daily_main"]["label"].replace("GPT-", "GPT ", 1),
        "credit": credit,
    }
    items = []
    for group, label in labels.items():
        budget = policy["budgets"].get(group) or {}
        unit = "USD" if group == "credit" else "tokens"
        balance = budget.get("remaining")
        reset = budget.get("expires_at")
        try:
            end = datetime.fromisoformat(reset)
            valid = (
                end > now
                and budget.get("status") == "AVAILABLE"
                and budget.get("unit") == unit
                and type(balance) in (float, int)
                and math.isfinite(balance)
                and balance >= 0
            )
        except (ValueError, TypeError, OverflowError):
            valid = False
        items.append(
            {
                "group": group,
                "label": label,
                "unit": unit,
                "remaining": balance if valid else None,
                "resets_at": end.astimezone(timezone(timedelta(hours=9))).isoformat() if valid else None,
            }
        )
    return {"checked_at": now.isoformat(), "items": items}


def quota_summary():
    """Short, process-wide cache for read-only displays. Never use this for admission."""
    global _quota_cache
    with _quota_lock:
        started = time.monotonic()
        if _quota_cache:
            saved, ttl, result = _quota_cache
            if saved >= _quota_changed and started - saved < ttl:
                if result is None:
                    raise Unavailable()
                return result
        try:
            policy = gateway("admin", "/models?detail=true")
            now = datetime.now(timezone.utc)
            result = _public_quotas(policy, now)
        except (Unavailable, KeyError, TypeError, AttributeError, ValueError):
            _quota_cache = (started, 5, None)
            raise Unavailable() from None
        ttl = min(
            [10]
            + [
                (datetime.fromisoformat(x["resets_at"]) - now).total_seconds()
                for x in result["items"]
                if x["resets_at"]
            ]
        )
        _quota_cache = (started, ttl, result)
        return result


def _invalidate_quotas():
    global _quota_changed
    _quota_changed = time.monotonic()


def publish(body, api_key):
    """Check changed IDs against the site's provider account before activating a policy."""
    current = catalog("admin")
    if body.get("version") != current["version"]:
        raise Unavailable(409)
    roles = body.get("roles")
    if not isinstance(roles, dict) or set(roles) != set(ORDER) or body.get("verified") is not True:
        raise Unavailable(422)
    for role, data in roles.items():
        name = data.get("model") if isinstance(data, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"gpt-[a-z0-9][a-z0-9.-]{0,75}", name):
            raise Unavailable(422)
        if current["roles"][role]["model"] == name:
            continue
        if not api_key:
            raise Unavailable()
        try:
            with httpx.Client(timeout=8, trust_env=False) as client:
                response = client.get(
                    "https://api.openai.com/v1/models/" + name, headers={"Authorization": "Bearer " + api_key}
                )
            if response.status_code != 200 or response.json().get("id") != name:
                raise Unavailable(422)
        except (ValueError, httpx.HTTPError):
            raise Unavailable() from None
    published = gateway("admin", "/models", body)
    _invalidate_quotas()
    return published


def options(session, project="home_chat"):
    policy = catalog(project)
    models = []
    for role in ORDER:
        data = policy["roles"][role]
        locked = role in PREFIX and not session
        models.append(
            {
                "name": data["model"],
                "role": role,
                "provider": "openai",
                "disabled": locked,
                "label": PREFIX.get(role, "") + data["label"] + (" (로그인 필요)" if locked else ""),
            }
        )
    return {
        "models": models,
        "default": models[0]["name"],
        "version": policy["version"],
        "expires_at": session.get("exp") if session else None,
    }


def resolve(project, selection, admin):
    policy = catalog(project)
    role = next((r for r, m in policy["roles"].items() if selection in (r, m["model"])), None)
    if role is None:
        raise ValueError("사용할 수 없는 모델입니다. 모델 목록을 갱신해 주세요.")
    if role in PREFIX and not admin:
        raise PermissionError("월 공용 모델은 관리자 로그인이 필요합니다.")
    return {
        "project": project,
        "version": policy["version"],
        "role": role,
        "model": policy["roles"][role]["model"],
    }


def pending(project, payload, delay):
    folder = DATA / "gpt-outbox"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / (payload["event_id"] + ".json")
    temp = path.with_suffix(".tmp")
    with temp.open("w") as f:
        json.dump({"project": project, "payload": payload, "after": time.time() + delay}, f)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(path)
    return path


def deliver(path):
    try:
        item = json.loads(path.read_text())
        if (
            item["after"] <= time.time()
            and gateway(item["project"], "/budget/settle", item["payload"])["settled"]
        ):
            path.unlink(missing_ok=True)
    except (OSError, ValueError, KeyError, Unavailable):
        return  # Keep for retry. Never replay the generation request.


async def retry_loop():
    while True:
        for path in (DATA / "gpt-outbox").glob("gpt2-*.json"):
            await asyncio.to_thread(deliver, path)
        await asyncio.sleep(60)


def reserve(route, request):
    size = 256 + sum(len(m["content"].encode()) + 32 for m in request["input"])
    if size > 64_000:
        raise ValueError("입력 자료가 너무 깁니다. 범위를 줄이거나 새 대화에서 시도해 주세요.")
    project = route["project"]
    event = "gpt2-" + uuid.uuid4().hex
    record = {"event_id": event, "outcome": "unknown"}
    try:
        path = pending(project, record, 1800)
    except OSError:
        raise Unavailable() from None
    try:
        result = gateway(
            project,
            "/budget/reserve",
            {
                "event_id": event,
                "project": project,
                "version": route["version"],
                "role": route["role"],
                "workload": "chat" if project == "home_chat" else "insight",
                "input_bound": size,
                "output_bound": request["max_output_tokens"],
            },
        )
    except Unavailable as error:
        if error.status in (409, 422):
            path.unlink(missing_ok=True)
        else:
            # No provider dispatch. A gateway timeout may have committed a reservation.
            pending(project, {"event_id": event, "outcome": "rejected"}, 60)
        raise
    if (
        result.get("duplicate") is not False
        or result.get("model") != request["model"]
        or result.get("version") != route["version"]
        or result.get("event_id") != event
    ):
        raise Unavailable()
    return event


def settlement(event, usage=None, rejected=False):
    data = {"event_id": event, "outcome": "rejected" if rejected else "unknown"}
    if not isinstance(usage, dict):
        return data
    details = usage.get("input_tokens_details") or {}
    if not isinstance(details, dict):
        return data
    counts = {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cached": details.get("cached_tokens", 0),
        "writes": details.get("cache_write_tokens", 0),
        "long_writes": details.get("cache_write_tokens_12h", details.get("cache_write_tokens", 0)),
    }
    if (
        all(type(x) is int and x >= 0 for x in counts.values())
        and counts["input_tokens"] > 0
        and counts["cached"] + counts["writes"] <= counts["input_tokens"]
        and counts["long_writes"] <= counts["writes"]
    ):
        data.update(**counts, outcome="used")
    return data


def finish(project, event, usage, rejected):
    payment = settlement(event, usage, rejected)
    try:
        deliver(pending(project, payment, 0))
    except OSError:
        # A conservative unknown record is already on disk.
        try:
            gateway(project, "/budget/settle", payment)
        except Unavailable:
            pass
    finally:
        _invalidate_quotas()


async def explain(route, turns, api_key):
    request = {"model": route["model"], "input": turns, "store": False, "max_output_tokens": 2200}
    event = await asyncio.to_thread(reserve, route, request)
    usage, rejected = None, False
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            result = await client.post(
                "https://api.openai.com/v1/responses",
                json=request,
                headers={"Authorization": "Bearer " + api_key},
            )
            rejected = result.status_code in (400, 401, 403, 404, 422, 429)
            result.raise_for_status()
            data = result.json()
            usage = data.get("usage")
            if data.get("status") == "completed":
                return "\n".join(
                    part["text"]
                    for item in data["output"]
                    for part in item.get("content", [])
                    if part["type"] == "output_text"
                )
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        pass
    finally:
        await asyncio.shield(asyncio.to_thread(finish, "dot", event, usage, rejected))
    raise Unavailable()
