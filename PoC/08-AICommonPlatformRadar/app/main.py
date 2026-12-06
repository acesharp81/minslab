from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from .config import get_settings
from .db import SessionLocal, init_db
from .logging_config import configure_logging
from .models import AuditLog, Notice, PipelineRun
from .routers import actions, collector, dashboard, extension_install, health, notices, reports, settings as settings_router
from .services.collector import run_collection
from .services.attachment_retention import purge_attachments_by_policy
from .services.batch_lock import BatchAlreadyRunning
from .services.supabase_store import get_supabase_store
from .services.runtime_settings import verify_admin_session
from .services.opinion_tracker import refresh_tracked_opinions_cached


settings = get_settings()
logger = logging.getLogger(__name__)


async def _refresh_opinion_tracking_loop() -> None:
    """Refresh reply badges centrally instead of on every dashboard visit."""
    await asyncio.sleep(30)
    while True:
        try:
            with SessionLocal() as db:
                await refresh_tracked_opinions_cached(
                    db, min_interval=timedelta(minutes=10),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled pre-notice opinion refresh failed")
        await asyncio.sleep(15 * 60)


async def _attachment_retention_loop() -> None:
    """Apply file retention even while procurement collection is paused."""
    await asyncio.sleep(60)
    while True:
        try:
            def cleanup() -> None:
                with SessionLocal() as db:
                    purge_attachments_by_policy(db)

            await asyncio.to_thread(cleanup)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled attachment retention cleanup failed")
        await asyncio.sleep(24 * 60 * 60)


async def _prewarm_operational_views() -> None:
    """Warm at startup and after batches, including batches in other processes."""
    await asyncio.sleep(2)

    def batch_version():
        with SessionLocal() as db:
            return db.scalar(select(func.max(PipelineRun.finished_at)).where(
                PipelineRun.run_kind == "collect",
                PipelineRun.status.in_(("success", "failed")),
            ))

    def prewarm() -> None:
        with SessionLocal() as db:
            notices.current_classification_notice_ids(db)
        if settings.g2b_mode == "live":
            reports.prewarm_statistics(("30d", "month", "year", "all"))

    previous = object()
    while True:
        try:
            version = await asyncio.to_thread(batch_version)
            if version != previous:
                await asyncio.to_thread(prewarm)
                previous = version
                logger.info("Operational views warmed after batch", extra={"batch_finished_at": str(version)})
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Operational view warming failed; retrying next interval")
        await asyncio.sleep(30)


def format_number(value) -> str:
    """Render dashboard numbers with thousands separators without changing API values."""
    try:
        number = float(value)
        if number.is_integer():
            return f"{int(number):,}"
        return f"{number:,.1f}"
    except (TypeError, ValueError):
        return str(value)


def _authorized(request: Request) -> bool:
    if verify_admin_session(request.cookies.get("poc08_admin_session", "")):
        return True
    supplied_proxy_token = request.headers.get("x-poc08-proxy-token", "")
    if settings.proxy_token and supplied_proxy_token and secrets.compare_digest(
        supplied_proxy_token, settings.proxy_token,
    ):
        return True
    if not settings.auth_enabled:
        return True
    authorization = request.headers.get("authorization", "")
    if settings.admin_token and authorization.startswith("Bearer "):
        return secrets.compare_digest(authorization[7:], settings.admin_token)
    if settings.admin_username and settings.admin_password and authorization.startswith("Basic "):
        try:
            decoded = base64.b64decode(authorization[6:], validate=True).decode("utf-8")
            username, password = decoded.split(":", 1)
            return secrets.compare_digest(username, settings.admin_username) and secrets.compare_digest(password, settings.admin_password)
        except (ValueError, UnicodeDecodeError):
            return False
    return False


@asynccontextmanager
async def lifespan(app: FastAPI):
    # A validated standby must not initialize/recover DB state or start a second
    # opinion worker before the previous API has drained and stopped.
    activation = settings.data_dir / "runtime" / "local-mirror-activation"
    if os.getenv("POC08_STANDBY", "0") == "1" and not activation.is_file():
        async def activate_background() -> None:
            while not activation.is_file():
                await asyncio.sleep(1)
            await _refresh_opinion_tracking_loop()
        task = asyncio.create_task(activate_background())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return
    settings.ensure_directories()
    configure_logging()
    init_db()
    local_notice_count = 0
    with SessionLocal() as db:
        interrupted = db.scalars(select(PipelineRun).where(PipelineRun.status == "running")).all()
        if interrupted:
            now = datetime.now(timezone.utc)
            for run in interrupted:
                run.status = "failed"
                run.finished_at = now
                run.error_message = "서비스 재시작으로 실행이 중단되었습니다. 다음 조건부 배치에서 재시도합니다."
                db.add(AuditLog(
                    event_type="pipeline_interrupted", entity_type="pipeline_run", entity_id=str(run.id),
                    detail_json=json.dumps({"reason": "service_restart"}, ensure_ascii=False),
                ))
            db.commit()
        local_notice_count = int(db.scalar(select(func.count(Notice.id))) or 0)
    statistics_prewarm_task = asyncio.create_task(_prewarm_operational_views())
    app.state.statistics_prewarm_task = statistics_prewarm_task
    reconcile_task = None
    opinion_refresh_task = asyncio.create_task(_refresh_opinion_tracking_loop())
    app.state.opinion_refresh_task = opinion_refresh_task
    attachment_retention_task = asyncio.create_task(_attachment_retention_loop())
    app.state.attachment_retention_task = attachment_retention_task
    if settings.supabase_enabled and local_notice_count == 0:
        def reconcile_cache() -> None:
            with SessionLocal() as db:
                get_supabase_store().reconcile(db)

        # Restore only an empty local cache. Normal commits and collection
        # batches already push their deltas, so a full merge on every restart
        # only competes with PoC7 for memory and disk bandwidth.
        reconcile_task = asyncio.create_task(asyncio.to_thread(reconcile_cache))
        app.state.supabase_reconcile_task = reconcile_task
    if settings.auto_seed_sample and settings.g2b_mode == "mock":
        with SessionLocal() as db:
            if (db.scalar(select(func.count(Notice.id))) or 0) == 0:
                await run_collection(db, settings.collect_lookback_days, analyze=True)
    yield
    if not opinion_refresh_task.done():
        opinion_refresh_task.cancel()
    if not attachment_retention_task.done():
        attachment_retention_task.cancel()
    await asyncio.gather(
        opinion_refresh_task, attachment_retention_task, return_exceptions=True,
    )
    if reconcile_task and not reconcile_task.done():
        reconcile_task.cancel()
    if statistics_prewarm_task and not statistics_prewarm_task.done():
        statistics_prewarm_task.cancel()
        await asyncio.gather(statistics_prewarm_task, return_exceptions=True)


app = FastAPI(
    title="조달췤! | 범정부 AI 공통기반 edition",
    version="0.1.0",
    description="나라장터 공고를 AI 서비스 사업과 비AI 서비스 사업으로 분류하고 범정부 AI 공통기반 활용 여부까지 점검하는 서비스",
    lifespan=lifespan,
)
app.state.templates = Jinja2Templates(directory=str(settings.project_root / "app" / "templates"))
app.state.templates.env.filters["number"] = format_number
app.mount("/static", StaticFiles(directory=str(settings.project_root / "app" / "static")), name="static")


@app.middleware("http")
async def authentication(request: Request, call_next):
    forwarded_prefix = request.headers.get("x-forwarded-prefix", "").rstrip("/")
    if forwarded_prefix == "/poc/ai-common-platform-radar":
        request.scope["app_root_path"] = forwarded_prefix
    route_path = request.scope.get("path", "")
    if (
        request.method.upper() in {"GET", "HEAD", "OPTIONS"}
        or route_path in {"/health", "/settings/login"}
        or route_path.startswith("/static/")
        or not settings.auth_enabled
    ):
        return await call_next(request)
    if not _authorized(request):
        return Response("인증이 필요합니다.", status_code=401, headers={"WWW-Authenticate": 'Basic realm="AI Common Platform Radar"'})
    return await call_next(request)


@app.exception_handler(RuntimeError)
async def runtime_error(_request: Request, exc: RuntimeError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(BatchAlreadyRunning)
async def batch_already_running(_request: Request, exc: BatchAlreadyRunning):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


for router in (health.router, dashboard.router, notices.router, reports.router, collector.router, actions.router, settings_router.router, extension_install.router):
    app.include_router(router)
