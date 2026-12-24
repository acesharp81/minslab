from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import atexit
import os
from threading import Lock, local
from typing import Any
from functools import lru_cache
from time import perf_counter

from ..services.request_timing import current


_lock = Lock()
_pools: dict[tuple[int, str], Any] = {}
_in_use = local()


def _reset(connection: Any) -> None:
    # Release advisory locks and clear session settings, temporary tables and plans.
    connection.autocommit = True
    try:
        connection.execute("DISCARD ALL", prepare=False)
    finally:
        connection.autocommit = False


def _pool(dsn: str, size: int) -> Any:
    from psycopg_pool import ConnectionPool

    key = (os.getpid(), dsn)
    with _lock:
        if key not in _pools:
            pool = ConnectionPool(
                dsn, min_size=0, max_size=size, timeout=5, max_idle=90, open=False,
                kwargs={"prepare_threshold": None}, reset=_reset,
                check=ConnectionPool.check_connection, num_workers=1,
            )
            pool.open()
            atexit.register(pool.close)
            _pools[key] = pool
        return _pools[key]



def psycopg_dsn(database_url: str) -> str:
    if database_url.startswith("postgresql+psycopg://"):
        return "postgresql://" + database_url.removeprefix("postgresql+psycopg://")
    return database_url


@lru_cache(maxsize=1)
def _timed_cursor() -> type:
    from psycopg import Cursor

    class TimedCursor(Cursor):
        def execute(self, *args, **kwargs):
            timing = current.get()
            if timing is None:
                return super().execute(*args, **kwargs)
            start = perf_counter()
            try:
                return super().execute(*args, **kwargs)
            finally:
                timing.query += perf_counter() - start
                timing.count += 1

    return TimedCursor


@contextmanager
def connect(database_url: str) -> Iterator[Any]:
    timing = current.get()
    if timing is None:
        with _connection(database_url) as connection:
            yield connection
        return
    start = perf_counter()
    acquired = None
    try:
        with _connection(database_url) as connection:
            acquired = perf_counter()
            previous = connection.cursor_factory
            connection.cursor_factory = _timed_cursor()
            try:
                yield connection
            finally:
                connection.cursor_factory = previous
    finally:
        end = perf_counter()
        timing.wait += (acquired or end) - start
        if acquired is not None:
            timing.hold += end - acquired


@contextmanager
def _connection(database_url: str) -> Iterator[Any]:
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured")
    import psycopg

    dsn = psycopg_dsn(database_url)
    size = int(os.getenv("POC07_DB_POOL_SIZE") or 0)
    if not 0 <= size <= 12:
        raise ValueError("Invalid POC07_DB_POOL_SIZE")
    # Nested work can hold an independent transaction or a session-level lease.
    if not size or getattr(_in_use, "active", False):
        with psycopg.connect(dsn) as connection:
            yield connection
        return
    _in_use.active = True
    try:
        with _pool(dsn, size).connection() as connection:
            yield connection
    finally:
        _in_use.active = False
