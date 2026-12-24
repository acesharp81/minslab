from __future__ import annotations

import time
import urllib.parse
from datetime import datetime, timezone

import requests

from ..adapters.national_assembly.base import AdapterError, SourcePayload


ROOT_URL = "https://record.assembly.go.kr/"


def body_view_url(official_url: str) -> str:
    parsed = urllib.parse.urlsplit(official_url)
    if parsed.scheme != "https" or parsed.hostname != "record.assembly.go.kr":
        raise AdapterError("unsupported official minutes host")
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    if not query.get("id", [""])[0].isdigit():
        raise AdapterError("official minutes URL has no numeric id")
    query["type"] = ["view"]
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query, doseq=True), ""))


def fetch_official_minutes_body(
    official_url: str, timeout_seconds: float = 55.0,
    *, source_key: str = "committee_minutes_body",
) -> SourcePayload:
    if source_key not in {"committee_minutes_body", "plenary_minutes_body"}:
        raise AdapterError("unsupported official minutes body source")
    view_url = body_view_url(official_url)
    headers = {"User-Agent": "PoC07-NationalAssembly/1.0 (+official-source-collector)"}
    # Recreate the session once on transient failures. Never retry parser or permanent HTTP errors.
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    for attempt in range(2):
        try:
            with requests.Session() as session:
                warmup = session.get(ROOT_URL, headers=headers, timeout=min(10.0, timeout_seconds))
                warmup.raise_for_status()
                retrieved_at = datetime.now(timezone.utc)
                response = session.get(
                    view_url, headers={**headers, "Referer": official_url},
                    timeout=(min(10.0, timeout_seconds), timeout_seconds),
                )
                response.raise_for_status()
                if response.status_code != 200:
                    raise AdapterError(f"official minutes body returned HTTP {response.status_code}")
                return SourcePayload(
                    source_key=source_key, content=response.content,
                    content_type=response.headers.get("Content-Type", "application/octet-stream"),
                    retrieved_at=retrieved_at, source_url=response.url, http_status=response.status_code,
                )
        except requests.HTTPError as exc:
            if attempt or exc.response is None or exc.response.status_code not in (408, 502, 503, 504):
                raise
        except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
            if attempt:
                raise
        time.sleep(2)
    raise AssertionError("unreachable")
