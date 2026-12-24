"""Allow-listed, free project STT. Providers are never inferred from other API keys."""
from __future__ import annotations

import base64
import math
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

import requests

MODELS = {
    "gemini": "gemini-transcribe-1",
    "groq": "whisper-large-v3",
    "cloudflare": "@cf/openai/whisper-large-v3-turbo",
}


@dataclass(frozen=True)
class Result:
    segments: list[dict[str, Any]]
    response_payload: dict[str, Any]
    usage_metadata: dict[str, Any]


def configured(settings: Any) -> list[str]:
    enabled = {p.strip() for p in getattr(settings, "free_stt_providers", "").split(",")}
    providers = [p for p in ("gemini", "groq")
                 if p in enabled and getattr(settings, p + "_api_key", "")]
    if ("cloudflare" in enabled and getattr(settings, "cloudflare_api_token", "")
            and re.fullmatch("[0-9a-fA-F]{32}", settings.cloudflare_account_id)):
        providers.append("cloudflare")
    return providers


def normalize(provider: str, payload: dict, duration: float) -> list[dict]:
    segments = []

    def append(text: str, start: Any, end: Any, speaker: str = "") -> None:
        start = float(str(start).removesuffix("s"))
        end = float(str(end).removesuffix("s"))
        if not 0 <= start < end or not math.isfinite(end) or start >= duration:
            raise ValueError("Invalid speech interval")
        if text.strip():
            segments.append(dict(text=text.strip(), start_seconds=start,
                                 end_seconds=min(duration, end), speaker=speaker or ""))

    if provider == "gemini":
        candidate = payload["candidates"][0]
        if candidate.get("finishReason", "STOP") != "STOP":
            raise ValueError("Incomplete transcription")
        for part in candidate["content"]["parts"]:
            transcription = part["audioTranscription"]
            words = transcription.get("words") or []
            if transcription.get("text"):
                append(transcription["text"], words[0].get("startOffset", 0) if words else 0,
                       words[-1]["endOffset"] if words else duration, transcription.get("speakerLabel"))
    else:
        if provider == "cloudflare":
            if not payload.get("success"):
                raise ValueError("Cloudflare error")
            payload = payload["result"]
        for part in payload.get("segments", []):
            append(part["text"], part["start"], part["end"])
        if not segments and payload.get("text"):
            append(payload["text"], 0, duration)
        if "text" not in payload and "segments" not in payload:
            raise ValueError("Missing transcription")
    return segments


def request(provider: str, settings: Any, audio: bytes) -> dict:
    model = MODELS[provider]
    opts = {"timeout": (5, 75), "allow_redirects": False}
    if provider == "gemini":
        response = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": settings.gemini_api_key},
            json={
                "contents": [{"parts": [{"inlineData": {
                    "mimeType": "audio/mp3", "data": base64.b64encode(audio).decode(),
                }}]}],
                "generationConfig": {"audioTranscriptionConfig": {
                    "languageCodes": ["ko-KR"], "diarization": True, "wordTimestamp": True,
                }},
            }, **opts,
        )
    elif provider == "groq":
        response = requests.post(
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": "Bearer " + settings.groq_api_key},
            files={"file": ("audio.mp3", audio, "audio/mpeg")},
            data={"model": model, "response_format": "verbose_json", "language": "ko"},
            **opts,
        )
    else:
        response = requests.post(
            f"https://api.cloudflare.com/client/v4/accounts/{settings.cloudflare_account_id}/ai/run/{model}",
            headers={"Authorization": "Bearer " + settings.cloudflare_api_token},
            json={"audio": base64.b64encode(audio).decode(), "language": "ko"},
            **opts,
        )
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("Unexpected response")
    return response.json()


class FreeTranscriber:
    def __init__(self, settings: Any):
        self.settings = settings
        self.providers = configured(settings)
        self.cooldown: dict[str, float] = {}

    def transcribe(self, audio: bytes, duration: float,
                   reserve: Callable[[str, str, str, float], bool]) -> Result | None:
        for provider in self.providers:
            if self.cooldown.get(provider, 0) > time.monotonic():
                continue
            model = MODELS[provider]
            request_id = str(uuid.uuid4())
            if not reserve(provider, model, request_id, duration):
                self.cooldown[provider] = time.monotonic() + 30
                continue
            try:
                payload = request(provider, self.settings, audio)
                segments = normalize(provider, payload, duration)
                return Result(segments, payload, dict(provider=provider, model=model,
                              request_id=request_id, audio_seconds=duration, cost_usd=0))
            except (requests.RequestException, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
                response = getattr(exc, "response", None)
                code = getattr(response, "status_code", 0)
                delay = 900 if code in (401, 403, 404) else 120 if code == 429 else 30
                if response is not None:
                    retry = response.headers.get("Retry-After", "")
                    if retry.isdigit():
                        delay = max(delay, min(int(retry), 86400))
                self.cooldown[provider] = time.monotonic() + delay
                print(f"stt.unavailable provider={provider} code={code} error={type(exc).__name__}", flush=True)
        return None
