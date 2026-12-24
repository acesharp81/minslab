"""Versioned, short-context OpenAI profiles for the MinsLab website."""

from __future__ import annotations

import hmac
import os
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..config import get_settings
from ..db.connection import connect
from ..db.openai_daily_budget import DailyTokenLimitReached
from . import shared_budget as ledger

GROUPS = {
    "daily_mini": "mini",
    "daily_main": "main",
    "light_luna": "credit",
    "light_terra": "credit",
    "standard_astra": "credit",
}


def authenticate(
    request: Request,
    x_minslab_gpt_token: str = Header(default=""),
    x_minslab_project: str = Header(default=""),
) -> None:
    if x_minslab_project not in ("admin", "home_chat", "dot"):
        raise HTTPException(403, "service_auth_required")
    expected = os.getenv("MINSLAB_GPT_" + x_minslab_project.upper())
    if not expected:
        try:
            expected = Path("/app/data/.minslab-gpt-" + x_minslab_project).read_text().strip()
        except OSError:
            expected = ""
    if len(expected) < 32 or not hmac.compare_digest(expected.encode(), x_minslab_gpt_token.encode()):
        raise HTTPException(403, "service_auth_required")
    request.state.project = x_minslab_project


router = APIRouter(prefix="/internal/v2", dependencies=[Depends(authenticate)])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Model(Strict):
    model: str = Field(pattern=r"^gpt-[a-z0-9][a-z0-9.-]{0,75}$")
    label: str = Field(min_length=1, max_length=60, pattern=r"^[a-zA-Z0-9가-힣 ._()-]+$")
    input: float = Field(gt=0, le=100)
    output: float = Field(gt=0, le=500)
    cached: float = Field(ge=0, le=100)


class Update(Strict):
    version: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=220)
    roles: dict[str, Model]
    verified: bool

    @model_validator(mode="after")
    def check_roles(self):
        if not self.verified or set(self.roles) != set(GROUPS) or len(self.reason.strip()) < 3:
            raise ValueError("review_required")
        if len({m.model for m in self.roles.values()}) != len(GROUPS):
            raise ValueError("duplicate_model")
        for role, m in self.roles.items():
            if m.cached > m.input or not m.label.strip():
                raise ValueError("invalid_rate_or_label")
            if GROUPS[role] != "credit" and m.model.startswith("gpt-6"):
                raise ValueError("credit_only")
        return self


class Event(Strict):
    event_id: str = Field(pattern=r"^gpt2-[a-f0-9]{32}$")


class Reserve(Event):
    project: Literal["dot", "home_chat"]
    role: str = Field(max_length=40)
    version: int = Field(gt=0)
    workload: Literal["chat", "insight"]
    input_bound: int = Field(gt=0, le=64000)
    output_bound: int = Field(gt=0, le=65536)


class Settlement(Event):
    outcome: Literal["used", "rejected", "unknown"]
    input_tokens: int = Field(default=0, ge=0, le=10_000_000)
    output_tokens: int = Field(default=0, ge=0, le=10_000_000)
    cached: int = Field(default=0, ge=0)
    writes: int = Field(default=0, ge=0)
    long_writes: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def check_usage(self):
        if self.long_writes > self.writes or self.cached + self.writes > self.input_tokens:
            raise ValueError("invalid_cache_usage")
        if (self.outcome == "used") != bool(self.input_tokens + self.output_tokens):
            raise ValueError("invalid_usage")
        return self


def charge(model: dict, data: Settlement) -> float:
    # Standard tier only. Admission caps input below long-context pricing.
    ir, out, cached = (Decimal(str(model[k])) for k in ("input", "output", "cached"))
    plain = data.input_tokens - data.cached - data.writes
    weighted = plain + (data.writes - data.long_writes) * Decimal("1.25") + data.long_writes * Decimal("2.5")
    return float((ir * weighted + data.cached * cached + out * data.output_tokens) / 1_000_000)


def current(c: Any) -> dict[str, Any]:
    v, roles = c.execute(
        "SELECT version,roles FROM gpt_policy_versions ORDER BY version DESC LIMIT 1"
    ).fetchone()
    return {"version": v, "roles": roles, "groups": GROUPS}


@router.get("/models")
def models(request: Request, detail: bool = False) -> dict[str, Any]:
    if detail and request.state.project != "admin":
        raise HTTPException(403, "admin_required")
    settings = get_settings()
    with connect(settings.database_url) as c:
        result = current(c)
        if detail:
            names = {"gpt-5.4-mini": "mini", "gpt-5.4": "main", "openai-shared": "credit"}
            result["budgets"] = {
                names[x["id"]]: x for x in ledger.snapshot(c, settings)["models"] if x["id"] in names
            }
            result["history"] = [
                {"version": v, "reason": msg, "at": at.isoformat(), "roles": roles}
                for v, msg, at, roles in c.execute(
                    "SELECT version,reason,created_at,roles FROM gpt_policy_versions ORDER BY version DESC LIMIT 15"
                )
            ]
            result["calls"] = [
                {"project": p, "model": m, "outcome": o, "count": n, "tokens": t, "cost": cost}
                for p, m, o, n, t, cost in c.execute("""
                SELECT project,model,outcome,count(*),sum(input_tokens+output_tokens),sum(cost_usd)
                FROM gpt_policy_calls JOIN shared_model_reservations USING(event_id)
                WHERE created_at >= now()-interval '24 hours' GROUP BY project,model,outcome
                ORDER BY project,model,outcome""")
            ]
        return result


@router.post("/models")
def publish(change: Update, request: Request) -> dict[str, Any]:
    if request.state.project != "admin":
        raise HTTPException(403, "admin_required")
    with connect(get_settings().database_url) as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended('gpt-profile-publication',0))")
        if current(c)["version"] != change.version:
            raise HTTPException(409, "policy_changed")
        c.execute(
            "INSERT INTO gpt_policy_versions(roles,reason) VALUES (%s,%s)",
            (Jsonb({k: v.model_dump() for k, v in change.roles.items()}), change.reason),
        )
        return current(c)


@router.post("/budget/reserve")
def reserve(data: Reserve, request: Request) -> dict[str, Any]:
    if data.project != request.state.project:
        raise HTTPException(403, "wrong_project")
    if data.role not in GROUPS or (data.project == "home_chat") != (data.workload == "chat"):
        raise HTTPException(422, "invalid_role_or_workload")
    settings = get_settings()
    with connect(settings.database_url) as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (data.event_id,))
        old = c.execute(
            """SELECT project,version,role,workload,input_bound,output_bound,settled,model
            FROM gpt_policy_calls JOIN shared_model_reservations USING(event_id)
            WHERE event_id=%s""",
            (data.event_id,),
        ).fetchone()
        if old:
            if old[:7] != (
                data.project,
                data.version,
                data.role,
                data.workload,
                data.input_bound,
                data.output_bound,
                False,
            ):
                raise HTTPException(409, "event_conflict")
            return {"event_id": data.event_id, "model": old[7], "version": data.version, "duplicate": True}
        policy = current(c)
        if data.version != policy["version"]:
            raise HTTPException(409, "policy_changed")
        model = policy["roles"][data.role]
        try:
            ledger.reserve(
                c,
                settings,
                data.event_id,
                data.project,
                model["model"],
                data.input_bound,
                data.output_bound,
                policy={**model, "group": GROUPS[data.role]},
            )
        except (DailyTokenLimitReached, ledger.BudgetUnavailable):
            raise HTTPException(409, "budget_unavailable") from None
        c.execute(
            """INSERT INTO gpt_policy_calls
            (event_id,version,role,workload,input_bound,output_bound) VALUES (%s,%s,%s,%s,%s,%s)""",
            (data.event_id, data.version, data.role, data.workload, data.input_bound, data.output_bound),
        )
        return {
            "event_id": data.event_id,
            "model": model["model"],
            "version": data.version,
            "duplicate": False,
        }


@router.post("/budget/settle")
def settle(data: Settlement, request: Request) -> dict[str, Any]:
    with connect(get_settings().database_url) as c:
        row = c.execute(
            """SELECT v.roles->p.role,p.outcome FROM gpt_policy_calls p
            JOIN gpt_policy_versions v USING(version) JOIN shared_model_reservations USING(event_id)
            WHERE event_id=%s AND project=%s FOR UPDATE OF p""",
            (data.event_id, request.state.project),
        ).fetchone()
        if not row:
            raise HTTPException(404, "unknown_event")
        if row[1] != "reserved":
            return {"settled": True, "duplicate": True}
        known = data.outcome == "used"
        result = ledger.settle(
            c,
            data.event_id,
            data.input_tokens if known else None,
            data.output_tokens if known else None,
            charge(row[0], data) if known else None,
            rejected=data.outcome == "rejected",
        )
        c.execute("UPDATE gpt_policy_calls SET outcome=%s WHERE event_id=%s", (data.outcome, data.event_id))
        return result
