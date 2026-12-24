"""Bounded timing measurements for public and private routes without recording inputs."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
import json
import logging
from time import perf_counter
from typing import Any

log = logging.getLogger("uvicorn.error")


@dataclass
class DBTime:
    wait: float = 0.0
    query: float = 0.0
    hold: float = 0.0
    count: int = 0


current: ContextVar[DBTime | None] = ContextVar("poc07_request_db", default=None)


def emit(event: str, **values: Any) -> None:
    log.info("%s", json.dumps({"event": event, **values}, separators=(",", ":")))


def ms(seconds: float) -> float:
    return round(1000 * seconds, 2)


class Timings:
    """Only the ASGI event loop updates these per-route totals."""
    def __init__(self) -> None:
        self.routes: dict[str, dict] = {}
        self.max_lag = 0.0

    def record(self, route: str, status: int, duration: float, db: DBTime) -> None:
        row = self.routes.setdefault(route, dict(requests=0, failed=0, slow=0, total_ms=0.0,
                                                 max_ms=0.0, db_ms=0.0, wait_ms=0.0))
        row["requests"] += 1
        row["failed"] += int(status >= 500)
        row["slow"] += int(duration >= 1)
        row["total_ms"] += ms(duration)
        row["max_ms"] = max(row["max_ms"], ms(duration))
        row["db_ms"] += ms(db.query)
        row["wait_ms"] += ms(db.wait)
        if duration >= 1 or status >= 500:
            emit("api.request.slow_or_failed", route=route, status=status, elapsed_ms=ms(duration),
                 acquire_ms=ms(db.wait), query_ms=ms(db.query), connection_ms=ms(db.hold), statements=db.count)

    def lag(self, delay: float) -> None:
        self.max_lag = max(self.max_lag, delay)
        if delay >= .25:
            emit("api.loop.delay", delay_ms=ms(delay))

    def flush(self) -> None:
        for name, row in self.routes.items():
            emit("api.route.minute", route=name, **{k:round(v, 2) for k,v in row.items()})
        emit("api.loop.minute", max_delay_ms=ms(self.max_lag))
        self.routes.clear()
        self.max_lag = 0.0

    async def monitor(self) -> None:
        last = perf_counter()
        while True:
            start = perf_counter()
            await asyncio.sleep(.5)
            now = perf_counter()
            self.lag(now - start - .5)
            if now - last >= 60:
                self.flush()
                last = now


class RequestTiming:
    def __init__(self, app: Any, metrics: Timings) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        status = 500
        db = DBTime()
        token = current.set(db)
        start = perf_counter()

        async def capture(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            current.reset(token)
            # Route templates have fixed cardinality and contain no IDs or search strings.
            route = getattr(scope.get("route"), "path", "<unmatched>")
            self.metrics.record(route, status, perf_counter() - start, db)
