"""The gateway owns all balances. Local storage only retries accounting messages."""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL = "gpt-5.4"
LATEST_MODEL = "gpt-6.3-astra"
# Display name, shared ledger card, standard input and output USD per million.
MODELS = {
    DEFAULT_MODEL: ("GPT-5.4", DEFAULT_MODEL, 2.5, 15),
    "gpt-5.4-mini": ("GPT-5.4 mini", "gpt-5.4-mini", 0.75, 4.5),
    LATEST_MODEL: ("GPT-6.3 Astra", "openai-shared", 8, 40),
}


@dataclass(frozen=True)
class Settings:
    key: str = field(repr=False)
    token: str = field(repr=False)
    gateway: str
    data_dir: Path = ROOT / "data"


def settings(root: Path = ROOT) -> Settings:
    sources = [os.environ, dotenv_values(root / ".env", interpolate=False)]
    if root.parent.name == "PoC":
        sources.append(dotenv_values(root.parent.parent / ".env", interpolate=False))

    def read(*names: str) -> str:
        return next((s[n].strip() for s in sources for n in names if s.get(n)), "")

    return Settings(
        read("OPENAI_API_KEY", "OpenAI_API_KEY"),
        read("USAGE_METER_TOKEN"),
        (read("USAGE_GATEWAY_URL") or "http://127.0.0.1:18071").rstrip("/"),
        root / "data",
    )


class BudgetError(RuntimeError):
    pass


class Gateway:
    def __init__(self, config: Settings, client: httpx.Client):
        self.config = config
        self.client = client

    def request(self, path: str, payload: dict | None = None) -> dict:
        if not self.config.token:
            raise BudgetError("공용 원장 인증이 필요합니다.")
        url = self.config.gateway + "/internal/" + path
        headers = {"x-minslab-meter-token": self.config.token}
        try:
            response = self.client.request(
                "POST" if payload else "GET", url, headers=headers, json=payload, timeout=5
            )
            if response.status_code == 409:
                raise BudgetError("공용 원장이 예약을 거절했습니다. 잔여 한도와 모델 설정을 확인하세요.")
            response.raise_for_status()
            value = response.json()
            if isinstance(value, dict):
                return value
        except (httpx.HTTPError, ValueError):
            pass
        raise BudgetError("공용 원장에 연결할 수 없습니다.")

    def models(self) -> dict:
        """Return only fields suitable for public display, even when offline."""
        cards = {}
        try:
            snapshot = self.request("budget/status")
            models = snapshot.get("models")
            for card in models if isinstance(models, list) else []:
                if isinstance(card, dict) and isinstance(card.get("id"), str):
                    cards[card["id"]] = card
        except BudgetError:
            pass
        rows = []
        for model, (name, pool, _, _) in MODELS.items():
            card = cards.get(pool, {})
            limit, remaining = card.get("limit"), card.get("remaining")
            if not (
                type(limit) in (int, float)
                and type(remaining) in (int, float)
                and 0 <= remaining <= limit
                and limit > 0
            ):
                limit = remaining = None
            rows.append(
                {
                    "id": model,
                    "label": name,
                    "monthly": pool == "openai-shared",
                    "limit": limit,
                    "remaining": remaining,
                    "expires_at": card.get("expires_at"),
                }
            )
        return {"default": DEFAULT_MODEL, "models": rows}

    def reserve(self, event_id: str, model: str, input_bound: int, output_bound: int) -> None:
        self.flush()
        result = self.request(
            "budget/reserve",
            {
                "project": "poc14",
                "event_id": event_id,
                "model": model,
                "input_bound": input_bound,
                "output_bound": output_bound,
            },
        )
        if result.get("event_id") != event_id or result.get("kind") != "shared_http":
            raise BudgetError("공용 원장의 예약을 확인할 수 없습니다.")

    def flush(self, event: dict | None = None) -> None:
        """Retry by event ID. Never store input text, model output or credentials."""
        self.config.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = sqlite3.connect(self.config.data_dir / "pending.sqlite3")
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
                if event:
                    db.execute("INSERT INTO pending VALUES(?,?)", (event["event_id"], json.dumps(event)))
            for key, raw in db.execute("SELECT id,body FROM pending").fetchall():
                message = json.loads(raw)
                settlement = {
                    k: message[k] for k in ("event_id", "input_tokens", "output_tokens", "cost_usd")
                }
                settlement["rejected"] = message.pop("rejected")
                if self.request("budget/settle", settlement).get("settled") is not True:
                    raise BudgetError("공용 원장 정산을 확인할 수 없습니다.")
                if type(self.request("usage-events", message).get("recorded")) is not bool:
                    raise BudgetError("사용량 기록을 확인할 수 없습니다.")
                with db:
                    db.execute("DELETE FROM pending WHERE id=?", (key,))
        finally:
            db.close()
