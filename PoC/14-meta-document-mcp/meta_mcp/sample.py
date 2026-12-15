"""Optional model smoke test using only a fixed, fictional example."""

from __future__ import annotations

import json
from uuid import uuid4

import httpx

from .budget import LATEST_MODEL, MODELS, Gateway

SAMPLE = "달빛도서관 운영 안내\n달빛도서관은 12월부터 매주 수요일에 밤 9시까지 문을 엽니다."
OUTPUT_BOUND = 1024


def usage_cost(model: str, usage: dict) -> float:
    inputs, outputs = usage["input_tokens"], usage["output_tokens"]
    if not all(type(n) is int and n >= 0 for n in (inputs, outputs)) or inputs + outputs == 0:
        raise ValueError("사용량 미확정")
    _, _, ir, out = MODELS[model]
    details = usage.get("input_tokens_details") or {}
    cached = details.get("cached_tokens", 0)
    writes = details.get("cache_write_tokens", 0)
    long_writes = (details.get("cache_write_tokens_details") or {}).get("ttl_12h_tokens", 0)
    if not all(type(n) is int and n >= 0 for n in (cached, writes, long_writes)):
        raise ValueError("캐시 사용량 미확정")
    if cached + writes > inputs or long_writes > writes:
        raise ValueError("캐시 사용량 불일치")
    regular = inputs - cached - writes
    cache_rate = 0.05 if model == LATEST_MODEL else 0.1
    weighted = regular + cached * cache_rate + (writes - long_writes) * 1.25 + long_writes * 2.5
    return round((weighted * ir + outputs * out) / 1_000_000, 8)


def sample_metadata(model: str, gateway: Gateway) -> dict:
    if model not in MODELS:
        raise ValueError("지원하지 않는 모델입니다.")
    if not gateway.config.key:
        raise ValueError("OpenAI API 키가 필요합니다.")
    payload = {
        "model": model,
        "input": SAMPLE,
        "store": False,
        "service_tier": "default",
        "instructions": "제목(title), 한 문장 요약(summary), 핵심어 배열(keywords)을 한국어로 추출해 JSON으로 반환하세요.",
        "reasoning": {"effort": "low"},
        "max_output_tokens": OUTPUT_BOUND,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "sample_metadata",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "summary": {"type": "string"},
                        "keywords": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["title", "summary", "keywords"],
                    "additionalProperties": False,
                },
            }
        },
    }

    def valid(data):
        return (
            isinstance(data["title"], str)
            and isinstance(data["summary"], str)
            and isinstance(data["keywords"], list)
            and all(isinstance(k, str) for k in data["keywords"])
        )

    return metered_json(payload, gateway, 1024, valid)


def metered_json(payload, gateway, input_bound, valid, on_call=None):
    model = payload["model"]
    if model not in MODELS or not gateway.config.key:
        raise ValueError("허용된 모델과 API 키를 확인하세요.")
    event_id = "poc14-" + uuid4().hex
    event = {
        "event_id": event_id,
        "project": "poc14",
        "provider": "openai",
        "model": model,
        "workload": payload["text"]["format"]["name"],
        "status": "FAILED",
        "http_status": 0,
        "input_tokens": None,
        "output_tokens": None,
        "cost_usd": None,
        "rejected": False,
    }
    gateway.reserve(event_id, model, input_bound, payload["max_output_tokens"])
    try:
        if on_call:
            on_call()
        response = gateway.client.post(
            "https://api.openai.com/v1/responses",
            json=payload,
            headers={"Authorization": "Bearer " + gateway.config.key},
            timeout=90,
        )
        event["http_status"] = response.status_code
        if response.status_code in (400, 401, 403, 404, 422, 429):
            event.update(rejected=True, cost_usd=0)
        response.raise_for_status()
        result = response.json()
        usage = result["usage"]
        event.update(
            cost_usd=usage_cost(model, usage),
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
        )
        if result.get("status") != "completed":
            raise ValueError("불완전한 응답")
        output = next(
            part["text"]
            for item in result["output"]
            if item.get("type") == "message"
            for part in item["content"]
            if part["type"] == "output_text"
        )
        data = json.loads(output)
        if not valid(data):
            raise ValueError("잘못된 메타데이터")
        event["status"] = "COMPLETED"
        return data
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError, StopIteration):
        raise RuntimeError("자료를 처리하지 못했습니다. 모델 연결과 사용량을 확인하세요.") from None
    finally:
        # An ambiguous response keeps the reservation counted as unknown.
        gateway.flush(event)
