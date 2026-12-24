from __future__ import annotations

from .db.topic_structure_repository import TopicStructureRepository
from .services.topic_structure import snapshot_evidence_items

import asyncio
from contextlib import asynccontextmanager
from threading import Event, Thread
import hmac
import json
import re
import requests
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response, JSONResponse
from fastapi.encoders import jsonable_encoder
from .services.public_response_cache import PublicResponseCache
from .services.brief_projection import BriefProjections
from .services.committee_projections import CommitteeProjections
from .services.request_timing import RequestTiming, Timings
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.gzip import GZipMiddleware

from .adapters.national_assembly.catalog import public_catalog
from .config import PROJECT_DIR, get_settings
from .db.bill_repository import BillRepository
from .db.committee_repository import CommitteeRepository
from .db.connection import connect
from .db.executive_briefing_repository import ExecutiveBriefingRepository
from .db.live_repository import LiveRepository
from .db.meeting_brief_repository import MeetingBriefRepository
from .db.openai_daily_budget import OpenAIDailyBudget
from .db.official_change_report_repository import OfficialChangeReportRepository
from .db.official_evidence_query import official_evidence_items
from .db.official_integration_repository import OfficialIntegrationRepository
from .db.policy_issue_repository import PolicyIssueRepository
from .db.review_repository import ReviewRepository
from .db.schedule_repository import ScheduleRepository
from .db.speaker_repository import SpeakerRepository
from .db.summary_repository import SummaryRepository
from .db.watch_delivery_repository import WatchDeliveryRepository
from .db.watch_operations_repository import WatchOperationsRepository
from .db.watch_repository import WatchRepository
from .db.watch_test_repository import WatchTestRepository
from .domain import AuthorityStatus, LifecycleStatus, ReconciliationStatus
from .domain.scope import TARGET_COMMITTEES, is_live_transcript_scope
from .domain.assembly_expansion import configured_entries, meeting_metadata, capture_allowed, LABEL as EXPANSION_LABEL
from .ingestion.schedule_worker import (
    ASSEMBLY_REFERENCE_SCHEMA,
    UPCOMING_SCHEDULE_SCHEMA,
)
from .services.insight_projections import InsightProjections
from .services.executive_briefing_query import filter_executive_briefings
from .services.integrated_brief_evidence import (
    attach_official_evidence_from_changes,
    official_evidence_ids,
)
from .services.meeting_brief import (
    OPENROUTER_FINAL_RETRY_MODEL,
    OPENROUTER_STRUCTURED_RETRY_MODEL,
    PROMPT_VERSION as MEETING_BRIEF_PROMPT_VERSION,
)
from .services.meeting_brief import link_tasks_to_topics
from .services.meeting_topic_groups import (
    attach_meeting_topic_groups,
    build_meeting_topic_ontology,
)
from .services.ontology_sources import select_current_ontology_brief
from .services.ontology_snapshot import OntologySnapshotCache
from .services.meeting_sessions import build_meeting_sessions
from .services.mistral_budget import mistral_usage_cost_usd
from .services.official_brief_integration import build_official_brief_integration
from .services.official_evidence_presentation import (
    build_official_evidence_presentations,
)
from .services.official_source_speakers import source_first_speaker_points
from .services.official_speaker_presentation import (
    apply_official_speakers,
    overlay_confirmed_brief_speakers,
    present_brief_speaker_references,
)
from .services.openrouter_summary import DEFAULT_MODEL as OPENROUTER_DEFAULT_MODEL
from .services.summary_client import summary_identity
from .services.transcript_presentation import (
    apply_speaker_overrides,
    default_speaker_name,
    executive_meeting_content_segments,
    group_transcript_segments,
)
from .services.watch_kakao import (
    KakaoNotificationProvider, KakaoProviderError, public_watch_context,
)
from .services.watch_replay_script import (
    REPLAY_ESTIMATED_DURATION_SECONDS,
    REPLAY_MODE,
    build_hasi_ai_replay_script,
)
from .services.watch_summary import (
    COMPATIBLE_PROMPT_VERSIONS as WATCH_REPORT_COMPATIBLE_PROMPT_VERSIONS,
)
from .services.web_security import (
    clear_watch_cookie,
    install_security_middleware,
    set_watch_cookie,
)
from .topic_report_api import router as topic_report_router

ALLOWED_INSTITUTIONS = {"EXECUTIVE", "LEGISLATURE"}


_public_responses = PublicResponseCache()
_brief_projections = BriefProjections()
_committee_projections = CommitteeProjections()
_insights = InsightProjections()


def _public_json_response(key, build, *, ttl: float) -> Response:
    # Run serialization in the sync endpoint's worker thread, not the ASGI loop.
    body = _public_responses.get(key,
        lambda: JSONResponse(jsonable_encoder(build())).body, ttl=ttl)
    return Response(body, media_type='application/json', headers={'Cache-Control': 'no-store'})


_timings = Timings()


@asynccontextmanager
async def _lifespan(application: FastAPI):
    stop = Event()
    monitor = asyncio.create_task(_timings.monitor())
    settings = get_settings()
    thread = insights_thread = brief_thread = None
    if settings.database_url:
        thread = Thread(
            target=_committee_projections.run,
            args=(stop, settings.database_url, settings.processed_data_dir / ".committee-public-v1.json"),
            daemon=True, name="committee-projections",
        )
        thread.start()
        insights_thread = Thread(
            target=_insights.run,
            args=(stop, settings.database_url, settings.processed_data_dir,
                  settings.national_assembly_timezone),
            daemon=True, name="insight-projections",
        )
        insights_thread.start()
        brief_thread = Thread(
            target=_brief_projections.run,
            args=(stop, settings.database_url, ended_live_broadcast_brief),
            daemon=True, name="brief-projections",
        )
        brief_thread.start()
    try:
        yield
    finally:
        stop.set()
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        for worker in (thread, insights_thread, brief_thread):
            if worker is not None:
                await asyncio.to_thread(worker.join, 1)


app = FastAPI(
    lifespan=_lifespan,
    title="국정ON API",
    version="0.1.0",
    description="공식 국회 자료의 수집·정규화·검색을 위한 POC-07 API",
)
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
install_security_middleware(app)
app.add_middleware(RequestTiming, metrics=_timings)


app.include_router(topic_report_router)
class SpeakerOverridePayload(BaseModel):
    display_name: str = Field(min_length=1, max_length=80)


class WatchRulePayload(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    include_terms: list[str] = Field(min_length=1, max_length=10)
    exclude_terms: list[str] = Field(default_factory=list, max_length=10)
    institution: str | None = None
    committee_name: str | None = Field(default=None, max_length=80)
    kakao_enabled: bool = False


class WatchRuleUpdatePayload(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    include_terms: list[str] | None = Field(default=None, min_length=1, max_length=10)
    exclude_terms: list[str] | None = Field(default=None, max_length=10)
    institution: str | None = None
    committee_name: str | None = Field(default=None, max_length=80)
    kakao_enabled: bool | None = None
    enabled: bool | None = None


class WatchTestBroadcastPayload(BaseModel):
    replay_mode: str = REPLAY_MODE
    kakao_delivery_enabled: bool = False


class WatchReviewDecisionPayload(BaseModel):
    decision: str
    note: str = Field(default="", max_length=500)
    reviewed_by: str = Field(default="operator", min_length=1, max_length=80)



def _clean_watch_terms(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        term = " ".join(str(value).split()).strip()
        if not term or len(term) > 60:
            raise HTTPException(
                status_code=422, detail="관심 문구는 1~60자로 입력해 주세요."
            )
        if term not in result:
            result.append(term)
    if not result:
        raise HTTPException(status_code=422, detail="관심 문구가 필요합니다.")
    return result


def _watch_subscriber(connection: object, token: str | None) -> UUID:
    if not get_settings().watch_alerts_enabled:
        raise HTTPException(
            status_code=503, detail="관심주제 알림 기능이 비활성화되어 있습니다."
        )
    subscriber_id = WatchRepository(connection).subscriber_for_token(token)
    if subscriber_id is None:
        raise HTTPException(
            status_code=401, detail="관심주제 세션을 다시 시작해 주세요."
        )
    return subscriber_id


def _watch_admin(token: str | None) -> None:
    settings = get_settings()
    expected = settings.watch_admin_token
    if not expected:
        raise HTTPException(
            status_code=503, detail="운영자 인증이 설정되지 않았습니다."
        )
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="운영자 인증이 필요합니다.")


def _public_meeting_brief(
    item: dict[str, object] | None,
    progress_item: dict[str, object] | None = None,
    *,
    include_content: bool = True,
) -> dict[str, object] | None:
    if not item:
        return None
    raw_brief = dict(item.get("brief") or {})
    normalized_brief = (
        attach_meeting_topic_groups(link_tasks_to_topics(raw_brief))
        if include_content
        else {"utterance_count": int(raw_brief.get("utterance_count") or 0)}
    )
    progress = dict(progress_item or {})
    current_cursor = int(progress.get("current_source_last_event_cursor") or 0)
    saved_cursor = int(item.get("source_last_event_cursor") or 0)
    newer_input_pending = bool(
        progress
        and (
            current_cursor > saved_cursor
            if current_cursor and saved_cursor
            else progress.get("transcript_hash")
            and progress.get("transcript_hash") != item["transcript_hash"]
        )
    )
    is_ai_result = item["provider"] in {"mistral", "nvidia", "openrouter", "openai", "gemini", "groq"}
    analysis_outdated = bool(
        is_ai_result
        and item.get("prompt_version") != MEETING_BRIEF_PROMPT_VERSION
        and progress.get("prompt_version") == MEETING_BRIEF_PROMPT_VERSION
        and progress.get("status") in {"PROCESSING", "DEFERRED"}
    )
    # Show an upgrade only while a newer prompt is actually processing.
    # Completed legacy reports remain current until an explicit backfill is accepted.
    # Only new transcript input invalidates the visible result.
    result_pending = newer_input_pending
    if not progress:
        total = int((item.get("brief") or {}).get("utterance_count") or 0)
        progress = {
            "status": "COMPLETED" if is_ai_result else "PROCESSING",
            "phase": "COMPLETED" if is_ai_result else "QUEUED",
            "total_utterances": total,
            "processed_utterances": total if is_ai_result else 0,
            "total_chunks": 0,
            "completed_chunks": 0,
        }
    finalization = raw_brief.get("finalization") or {}
    if finalization:
        from .services.meeting_progress import stage_progress
        progress['stages'] = [dict(s) for s in (finalization.get('stages') or stage_progress(finalization))]
        if finalization.get('phase') == 'CONSOLIDATING':
            for stage in progress['stages']:
                if stage['key'] == 'INTEGRATION':
                    stage.update(status='WAITING' if finalization.get('status') == 'DEFERRED' else 'PROCESSING',
                                 completed=finalization.get('integration_batches_done', 0),
                                 total=finalization.get('integration_batches_total'), unit='묶음')
        progress['retry_after'] = finalization.get('retry_after')
    finalizing = bool(finalization and finalization.get("status") != "COMPLETED")
    if finalizing:
        progress = {**progress, "status": "DEFERRED" if finalization.get("status") == "DEFERRED" else "PROCESSING",
                    "phase": finalization.get("phase") or "FINALIZING"}
    if finalizing and finalization.get("phase") in {"STRUCTURING", "CONSOLIDATING"} and finalization.get("integration_batches_total"):
        progress = {**progress, "phase": "CONSOLIDATING", "completed_chunks": finalization.get("integration_batches_done", 0),
                    "total_chunks": finalization["integration_batches_total"]}
    ready = is_ai_result and not result_pending and not finalizing
    return {
        "brief_id": item["brief_id"],
        "broadcast_id": item["broadcast_id"],
        "transcript_hash": item["transcript_hash"],
        "provider": item["provider"],
        "model": item["model"],
        "prompt_version": item["prompt_version"],
        "authority_status": item["authority_status"],
        "review_status": item["review_status"],
        "generated_at": item["generated_at"],
        "brief": normalized_brief,
        "brief_content_loaded": include_content,
        "brief_status": "READY" if ready else "PROCESSING",
        "brief_progress": progress,
        "brief_finalization": finalization,
        "brief_is_stale": result_pending,
        "brief_upgrade_pending": analysis_outdated,
        "brief_upgrade_status": progress.get("status") if analysis_outdated else None,
        "brief_outdated_reason": "NEW_TRANSCRIPT" if newer_input_pending else None,
        "previous_utterance_count": int(
            (item.get("brief") or {}).get("utterance_count") or 0
        )
        if newer_input_pending
        else None,
    }


def _present_transcript(
    connection: object,
    snapshot: dict[str, object],
    *,
    official_speakers: bool = True,
) -> dict[str, object]:
    for broadcast in snapshot.get("broadcasts", []):
        if broadcast.get("source_system") == "assembly.webcast.go.kr":
            broadcast.update(meeting_metadata(broadcast.get("external_id")))
    broadcast_ids = [item["broadcast_id"] for item in snapshot.get("broadcasts", [])]
    speaker_repository = SpeakerRepository(connection)
    overrides = speaker_repository.override_map(broadcast_ids)
    raw_segments = list(snapshot.get("segments", []))
    institution_rows = connection.execute(
        "SELECT id, institution FROM live_broadcasts WHERE id = ANY(%s)",
        (broadcast_ids,),
    ).fetchall() if broadcast_ids else []
    executive_ids = {
        broadcast_id for broadcast_id, institution in institution_rows
        if institution == "EXECUTIVE"
    }
    excluded_pre_meeting = 0
    for broadcast_id in executive_ids:
        source = [item for item in raw_segments if item.get("broadcast_id") == broadcast_id]
        meeting_content = executive_meeting_content_segments(source)
        if len(meeting_content) < len(source):
            included = {item.get("segment_id") for item in meeting_content}
            excluded = {
                item.get("segment_id") for item in source
                if item.get("segment_id") not in included
            }
            raw_segments = [
                item for item in raw_segments
                if item.get("segment_id") not in excluded
            ]
            excluded_pre_meeting += len(excluded)
    segments = apply_speaker_overrides(raw_segments, overrides)
    if official_speakers:
        segments = apply_official_speakers(segments)
    snapshot["segments"] = segments
    snapshot["speaker_options"] = {
        str(broadcast_id): [
            {
                **item,
                "effective_display_name": item["display_name"]
                or default_speaker_name(item["source_speaker_label"]),
                "overridden": bool(item["display_name"]),
            }
            for item in speaker_repository.options(broadcast_id)
        ]
        for broadcast_id in broadcast_ids
    }
    utterances = group_transcript_segments(segments)
    settings = get_settings()
    summary_provider, summary_model, prompt_version = summary_identity(settings)
    cached_summaries = SummaryRepository(connection).summary_map(
        broadcast_ids,
        provider=summary_provider,
        model=summary_model,
        prompt_version=prompt_version,
        utterances=utterances,
    )
    cached_count = 0
    for utterance in utterances:
        cached = cached_summaries.get(
            (
                utterance["broadcast_id"],
                utterance["content_hash"],
            )
        )
        if not cached:
            continue
        utterance["summary"] = cached["summary"]
        utterance["summary_kind"] = "AI_CACHED"
        utterance["summary_provider"] = cached["provider"]
        utterance["summary_model"] = cached["model"]
        utterance["summary_generated_at"] = cached["created_at"]
        utterance["live_insight"] = cached.get("live_insight") or None
        cached_count += 1
    from .db.live_discussion_repository import LiveDiscussionRepository
    LiveDiscussionRepository(connection).attach(utterances)
    lifecycle_by_broadcast = {
        item["broadcast_id"]: str(item.get("lifecycle_status") or "")
        for item in snapshot.get("broadcasts", [])
    }
    sessions = build_meeting_sessions(
        utterances,
        lifecycle_by_broadcast=lifecycle_by_broadcast,
    )
    snapshot["utterances"] = utterances
    snapshot["meeting_sessions"] = sessions
    snapshot["meeting_session_summary"] = {
        "count": len(sessions),
        "active_count": sum(1 for item in sessions if item["status"] == "ACTIVE"),
        "checkpointed_count": sum(
            1 for item in sessions if item["status"] == "CHECKPOINTED"
        ),
    }

    snapshot["presentation_summary"] = {
        "excluded_pre_meeting_segment_count": excluded_pre_meeting,
        "segment_count": len(segments),
        "utterance_count": len(utterances),
        "ai_summary_count": cached_count,
        "gemini_summary_count": sum(
            1 for item in utterances if item.get("summary_provider") == "gemini"
        ),
        "extractive_fallback_count": len(utterances) - cached_count,
        "mistral_summary_count": sum(
            1 for item in utterances if item.get("summary_provider") == "mistral"
        ),
    }
    return snapshot


@app.get("/api/health", tags=["system"])
def health() -> dict[str, object]:
    settings = get_settings()
    return {
        "status": "ok",
        "project": "POC-07",
        "phase": "open-beta",
        "environment": settings.national_assembly_env,
        "data_sources_verified": True,
        "ai_enrichment_enabled": settings.ai_enrichment_enabled,
    }


@app.get("/api/meta", tags=["system"])
def metadata() -> dict[str, object]:
    return {
        "project": {
            "id": "POC-07",
            "name": "국정ON",
            "english_name": "GukjeongON",
        },
        "statuses": {
            "lifecycle": [item.value for item in LifecycleStatus],
            "authority": [item.value for item in AuthorityStatus],
            "reconciliation": [item.value for item in ReconciliationStatus],
        },
        "official_and_ai_separated": True,
        "target_committees": list(TARGET_COMMITTEES),
    }


def _usage_reset_at(period: str, timezone_name: str) -> str:
    now_utc = datetime.now(ZoneInfo("UTC"))
    if period == "DAILY":
        reset_utc = (now_utc + timedelta(days=1)).replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
    else:
        if now_utc.month == 12:
            reset_utc = now_utc.replace(
                year=now_utc.year + 1,
                month=1,
                day=1,
                hour=0,
                minute=0,
                second=0,
                microsecond=0,
            )
        else:
            reset_utc = now_utc.replace(
                month=now_utc.month + 1,
                day=1,
                hour=0,
                minute=0,
                second=0,
                microsecond=0,
            )
    return reset_utc.astimezone(ZoneInfo(timezone_name)).isoformat()


def _configured_model_workloads(settings: object) -> dict[tuple[str, str], set[str]]:
    catalog: dict[tuple[str, str], set[str]] = {}

    def add(provider: str, model: str, workload: str) -> None:
        normalized_provider = str(provider or "").strip().lower()
        normalized_model = str(model or "").strip()
        if normalized_provider and normalized_model:
            catalog.setdefault(
                (normalized_provider, normalized_model), set()
            ).add(workload)

    provider, summary_model, _ = summary_identity(settings)
    if getattr(settings, "model_workload_groups_enabled", False):
        add('openai', settings.openai_mini_model, '실시간 부분요약·일반 구조화')
        add('openrouter', summary_model, '실시간 부분요약 경쟁 풀')
        add('openai', settings.openai_integration_model, '통합·주제별 보고서·고난도 검증')
        add('openai', settings.openai_advanced_model, '통합 실패 보완 · 월 배정액 이내')
        add('mistral', settings.executive_transcription_model, '음성 전사')
        if settings.watch_llm_enabled:
            add(settings.watch_llm_provider,settings.watch_llm_model or summary_model,'관심주제 브리핑')
        return catalog
    if settings.ai_enrichment_enabled:
        add(provider, summary_model, "발언 요약")
        add(provider, summary_model, "공식 보고서 ↔ LIVE 초안 변화 분석")
        meeting_provider = str(
            settings.meeting_brief_provider or provider
        ).strip().lower()
        if meeting_provider == "auto":
            if settings.meeting_brief_nvidia_enabled:
                add(
                    "nvidia",
                    settings.meeting_brief_nvidia_model,
                    "회의 보고서 우선 생성",
                )
            add(
                "openrouter",
                settings.meeting_brief_model or OPENROUTER_FINAL_RETRY_MODEL,
                "회의 보고서 생성",
            )
            add(
                "openai",
                settings.meeting_brief_openai_model or "gpt-5.4-mini",
                "회의 보고서 예비",
            )
        else:
            meeting_model = (
                settings.meeting_brief_model or OPENROUTER_FINAL_RETRY_MODEL
                if meeting_provider == "openrouter"
                else settings.meeting_brief_openai_model or "gpt-5.4-mini"
                if meeting_provider == "openai"
                else settings.meeting_brief_nvidia_model
                if meeting_provider == "nvidia"
                else settings.meeting_brief_mistral_model or "mistral-small-2603"
            )
            add(meeting_provider, meeting_model, "회의 보고서 생성")
        if meeting_provider != "mistral":
            add(
                "mistral",
                settings.meeting_brief_mistral_model or "mistral-small-2603",
                "회의 보고서 콜드 스탠바이",
            )
        if meeting_provider == "openrouter":
            add(meeting_provider, OPENROUTER_STRUCTURED_RETRY_MODEL, "구조화 재시도")
            add(meeting_provider, OPENROUTER_FINAL_RETRY_MODEL, "최종 합성 재시도")
            add(
                meeting_provider,
                OPENROUTER_FINAL_RETRY_MODEL,
                "LIVE 주제 ↔ 최종 보고서 연관관계 분석",
            )
    if settings.watch_llm_enabled:
        add(
            settings.watch_llm_provider,
            settings.watch_llm_model or summary_model,
            "관심주제 브리핑",
        )
    if settings.topic_reports_enabled:
        add(
            "openrouter",
            settings.topic_report_model or OPENROUTER_FINAL_RETRY_MODEL,
            "주제별 보고서 생성",
        )
    if settings.official_change_reports_enabled:
        add(
            "openrouter",
            settings.official_change_report_model
            or settings.llm_model
            or OPENROUTER_DEFAULT_MODEL,
            "공식화 변화 보고서 생성",
        )
    add(
        "mistral",
        settings.executive_transcription_model,
        "국무회의 STT",
    )
    return catalog


MODEL_WORKLOAD_LABELS = {
    "utterance_summary": "발언 요약",
    "official_revision": "공식 보고서 ↔ LIVE 초안 변화 분석",
    "meeting_brief": "회의 보고서 생성",
    "meeting_brief_lineage": "LIVE 주제 ↔ 최종 보고서 연관관계 분석",
    "topic_report": "주제별 보고서 생성",
    "official_change_report": "공식화 변화 보고서 생성",
    "watch_summary": "관심주제 브리핑",
}


def _model_vendor_label(provider: str, model: str) -> str:
    prefixes = {
        "nvidia/": "NVIDIA",
        "liquid/": "Liquid AI",
        "dots-studio/": "Dots",
        "openai/": "OpenAI",
        "google/": "Google",
    }
    lowered = model.lower()
    for prefix, label in prefixes.items():
        if lowered.startswith(prefix):
            return label
    if provider == "mistral" or lowered.startswith(("mistral-", "voxtral-")):
        return "Mistral AI"
    if provider == "openai":
        return "OpenAI"
    return provider.title() if provider else "기타"


def _model_usage_payload(
    settings: object,
    monthly_usage: list[dict[str, object]],
    gateway: dict[str, object],
    openai_usage: dict[str, int] | None = None,
) -> list[dict[str, object]]:
    configured = _configured_model_workloads(settings)
    monthly = {
        (str(item.get("provider") or ""), str(item.get("model") or "")): item
        for item in monthly_usage
        if item.get("provider") and item.get("model")
    }
    daily: dict[tuple[str, str], dict[str, object]] = {}
    for item in gateway.get("breakdown") or []:
        model = str(item.get("model") or "").strip()
        if not model:
            continue
        key = ("openrouter", model)
        target = daily.setdefault(
            key, {"request_count": 0, "workloads": set(), "statuses": {}}
        )
        count = int(item.get("count") or 0)
        target["request_count"] = int(target["request_count"]) + count
        workload = str(item.get("workload") or "").strip()
        if workload:
            target["workloads"].add(MODEL_WORKLOAD_LABELS.get(workload, workload))
        status_name = str(item.get("status") or "UNKNOWN")
        target["statuses"][status_name] = (
            int(target["statuses"].get(status_name, 0)) + count
        )
    if openai_usage:
        daily[("openai", settings.meeting_brief_openai_model)] = {
            "request_count": openai_usage["request_count"],
            "total_tokens": openai_usage["total_tokens"],
            "workloads": {"회의 보고서 생성"},
            "statuses": {},
        }
    keys = set(configured) | set(monthly) | set(daily)
    result: list[dict[str, object]] = []
    for provider, model in keys:
        month = monthly.get((provider, model), {})
        today = daily.get((provider, model), {})
        usage = {
            "input_tokens": int(month.get("input_tokens") or 0),
            "output_tokens": int(month.get("output_tokens") or 0),
            "audio_cost_usd": float(month.get("audio_cost_usd") or 0),
        }
        cost_usd = (
            mistral_usage_cost_usd(
                usage,
                input_usd_per_million=settings.mistral_input_usd_per_million,
                output_usd_per_million=settings.mistral_output_usd_per_million,
            )
            if provider == "mistral" else 0.0
        )
        if provider == "openrouter":
            access_label = "OpenRouter 경유"
        elif provider == "mistral":
            access_label = "Mistral 직접"
        elif provider == "openai":
            access_label = "OpenAI 직접"
        elif provider == "nvidia":
            access_label = "NVIDIA NIM 직접"
        else:
            access_label = f"{provider} 직접"
        result.append({
            "provider": provider,
            "model": model,
            "vendor_label": _model_vendor_label(provider, model),
            "access_label": access_label,
            "configured": (provider, model) in configured,
            "workloads": sorted(
                configured.get((provider, model), set())
                | set(today.get("workloads") or set())
            ),
            "today_request_count": int(today.get("request_count") or 0),
            "today_total_tokens": int(today.get("total_tokens") or 0),
            "monthly_request_count": int(month.get("request_count") or 0),
            "input_tokens": int(month.get("input_tokens") or 0),
            "output_tokens": int(month.get("output_tokens") or 0),
            "total_tokens": int(month.get("total_tokens") or 0),
            "audio_request_count": int(month.get("audio_request_count") or 0),
            "audio_seconds": float(month.get("audio_seconds") or 0),
            "cost_usd": round(cost_usd, 6),
            "statuses": today.get("statuses") or {},
        })
    return sorted(
        result,
        key=lambda item: (
            {"nvidia": 0, "openrouter": 1, "openai": 2, "mistral": 3}.get(str(item["provider"]), 4),
            not bool(item["configured"]),
            -int(item["today_request_count"]),
            -int(item["monthly_request_count"])
            - int(item["audio_request_count"]),
            str(item["model"]),
        ),
    )


@app.get("/api/ai/usage", tags=["system"])
def ai_usage() -> dict[str, object]:
    settings = get_settings()
    mistral_usage = {
        "request_count": 0, "input_tokens": 0, "output_tokens": 0,
        "total_tokens": 0, "audio_request_count": 0,
        "audio_seconds": 0.0, "audio_cost_usd": 0.0,
    }
    local_openrouter = 0
    openai_usage = {
        "request_count": 0, "input_tokens": 0, "output_tokens": 0,
        "total_tokens": 0, "unknown_tokens": 0, "reserved_tokens": 0,
    }
    monthly_model_usage: list[dict[str, object]] = []
    auxiliaries = []
    status = "AVAILABLE"
    if settings.database_url:
        try:
            with connect(settings.database_url) as connection:
                repository = SummaryRepository(connection)
                mistral_usage.update(repository.monthly_provider_usage("mistral"))
                local_openrouter = repository.daily_usage("openrouter")
                openai_usage = OpenAIDailyBudget(connection).today()
                monthly_model_usage = repository.monthly_model_usage()
                from .db.auxiliary_model_budget import AuxiliaryModelBudget
                for provider, zone in (("groq","UTC"),("gemini","America/Los_Angeles")):
                    if getattr(settings, provider + "_aux_enabled", False):
                        auxiliaries.append({"provider":provider,
                            "model":getattr(settings,provider+"_aux_model"),
                            "daily_token_cap":getattr(settings,provider+"_aux_daily_tokens"),
                            "daily_request_cap":getattr(settings,provider+"_aux_daily_requests"),
                            "reset_timezone":zone,"scope":"POC7_SUB_BUDGET",
                            **AuxiliaryModelBudget(connection).today(provider,zone)})
        except Exception:
            status = "UNAVAILABLE"
    gateway: dict[str, object] = {}
    if settings.openrouter_gateway_status_url:
        try:
            response = requests.get(settings.openrouter_gateway_status_url, timeout=2.0)
            response.raise_for_status()
            gateway = response.json()
        except Exception:
            status = "UNAVAILABLE"
    openrouter_used = int(gateway.get("reserved", local_openrouter))
    openrouter_limit = int(gateway.get("operational_limit") or settings.openrouter_daily_limit)
    mistral_cost = mistral_usage_cost_usd(
        mistral_usage,
        input_usd_per_million=settings.mistral_input_usd_per_million,
        output_usd_per_million=settings.mistral_output_usd_per_million,
    )
    models = _model_usage_payload(
        settings, monthly_model_usage, gateway, openai_usage,
    )
    openrouter_official_limit = int(gateway.get("official_limit") or 1000)
    groups = []
    if settings.model_workload_groups_enabled and status == 'AVAILABLE':
        try:
            from .services.grouped_models import usage_groups
            with connect(settings.database_url) as connection:
                groups = usage_groups(settings, connection,
                    router_left=max(0,openrouter_limit-openrouter_used), router_limit=openrouter_limit,
                    mistral_left=float(settings.mistral_monthly_credit_usd)-mistral_cost)
        except Exception:
            status = 'UNAVAILABLE'
    return {
        "provider": "combined",
        "workload_groups": groups,
        "shared_budget": gateway.get("shared_budget", {}),
        "usage_scope": "PoC7·PoC10·PoC11 공용 운영 예산 · 제공사 실제 잔액 아님",
        "auxiliary_models": auxiliaries,
        "provider_label": "Mini + OpenRouter 부분요약 · GPT-5.4 + Terra 통합 · Mistral 음성",
        "model": f"{settings.llm_model or '-'} · {settings.executive_transcription_model}",
        "used": openrouter_used, "limit": openrouter_official_limit,
        "operational_limit": openrouter_limit,
        "unit": "requests", "period": "DAILY",
        "request_count": openrouter_used,
        "usage_percent": round(
            (openrouter_used / openrouter_official_limit) * 100, 2
        ) if openrouter_official_limit else 0,
        "resets_at": _usage_reset_at("DAILY", settings.national_assembly_timezone),
        "status": status,
        "model_count": len(models),
        "platform_count": len({
            str(item["provider"]) for item in models
        }),
        "models": models,
        "providers": [
            {
                "provider": "nvidia", "period": "MONTHLY",
                "limit": None,
                "models": [
                    item for item in models if item["provider"] == "nvidia"
                ],
            },
            {
                "provider": "openrouter", "period": "DAILY",
                "used": openrouter_used, "limit": openrouter_official_limit,
                "operational_limit": openrouter_limit,
                "usage_percent": round(
                    (openrouter_used / openrouter_official_limit) * 100, 2
                ) if openrouter_official_limit else 0,
                "resets_at": _usage_reset_at(
                    "DAILY", settings.national_assembly_timezone
                ),
                "official_limit": openrouter_official_limit,
                "completed": int(gateway.get("completed") or 0),
                "failed": int(gateway.get("failed") or 0),
                "remaining": max(
                    0, openrouter_official_limit - openrouter_used
                ),
                "operational_remaining": max(
                    0, openrouter_limit - openrouter_used
                ),
                "combined_projects": True,
                "breakdown": gateway.get("breakdown") or [],
                "models": [
                    item for item in models
                    if item["provider"] == "openrouter"
                ],
            },
            {
                "provider": "openai", "period": "DAILY", "unit": "tokens",
                "model": settings.meeting_brief_openai_model,
                "used": openai_usage["total_tokens"] + openai_usage["unknown_tokens"],
                "limit": settings.openai_daily_token_limit,
                "remaining": max(0, settings.openai_daily_token_limit
                                 - openai_usage["total_tokens"]
                                 - openai_usage["unknown_tokens"]
                                 - openai_usage["reserved_tokens"]),
                "usage_percent": round(
                    (openai_usage["total_tokens"] + openai_usage["unknown_tokens"])
                    / settings.openai_daily_token_limit * 100, 2
                ) if settings.openai_daily_token_limit else 0,
                "resets_at": _usage_reset_at(
                    "DAILY", settings.national_assembly_timezone
                ),
                **openai_usage,
                "models": [item for item in models if item["provider"] == "openai"],
            },
            {
                "provider": "mistral", "period": "MONTHLY",
                **mistral_usage, "cost_usd": round(mistral_cost, 6),
                "credit_usd": float(settings.mistral_monthly_credit_usd),
                "usage_percent": round(
                    (mistral_cost / float(settings.mistral_monthly_credit_usd)) * 100,
                    2,
                ) if settings.mistral_monthly_credit_usd else 0,
                "resets_at": _usage_reset_at(
                    "MONTHLY", settings.national_assembly_timezone
                ),
                "transcription_model": settings.executive_transcription_model,
                "models": [
                    item for item in models
                    if item["provider"] == "mistral"
                ],
            },
        ],
    }


def _schedule_range(days: int) -> dict[str, object]:
    settings = get_settings()
    today = datetime.now(ZoneInfo(settings.national_assembly_timezone)).date()
    end_date = today + timedelta(days=days - 1)
    snapshot_path = settings.processed_data_dir / "upcoming_schedule.json"
    try:
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        if snapshot.get("schema_version") != UPCOMING_SCHEDULE_SCHEMA:
            raise ValueError("upcoming schedule contract mismatch")
        items = [
            item
            for item in snapshot.get("items", [])
            if today.isoformat()
            <= str(item.get("scheduled_date", ""))
            <= end_date.isoformat()
        ]
        source_status = "OFFICIAL"
        generated_at = snapshot.get("generated_at")
    except (FileNotFoundError, json.JSONDecodeError, ValueError):
        if not settings.database_url:
            return {
                "items": [],
                "count": 0,
                "target_committee_count": 0,
                "start_date": today,
                "end_date": end_date,
                "days": days,
                "source_status": "SYNC_PENDING",
            }
        try:
            with connect(settings.database_url) as connection:
                items = []
                for offset in range(days):
                    items.extend(
                        ScheduleRepository(connection).list_schedule_for_date(
                            today + timedelta(days=offset)
                        )
                    )
        except Exception as exc:
            raise HTTPException(
                status_code=503, detail="정규화 데이터베이스를 사용할 수 없습니다."
            ) from exc
        source_status = "OFFICIAL_DB_FALLBACK"
        generated_at = None
    return {
        "items": items,
        "count": len(items),
        "target_committee_count": sum(
            bool(item.get("is_target_committee")) for item in items
        ),
        "start_date": today,
        "end_date": end_date,
        "date": today,
        "days": days,
        "generated_at": generated_at,
        "source_status": source_status,
    }


def mark_confirmed_broadcast_schedules(
    items: list[dict[str, object]],
    live_status: dict[str, object],
    *,
    today: date,
    completed_broadcasts: list[dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    result = [dict(item) for item in items]
    ended = [dict(item) for item in (completed_broadcasts or [])]
    used_ended_ids: set[str] = set()
    assembly_status = (
        (live_status.get("assembly") or {}).get("items") or []
        if isinstance(live_status.get("assembly"), dict) else []
    )
    executive_status = (
        live_status.get("executive")
        if isinstance(live_status.get("executive"), dict) else {}
    )

    def completed_candidate(item: dict[str, object]) -> dict[str, object] | None:
        scheduled_date = str(item.get("scheduled_date") or "")
        committee_name = str(item.get("committee_name") or "")
        candidates = [
            candidate for candidate in ended
            if str(candidate.get("broadcast_id") or "") not in used_ended_ids
            and str(candidate.get("broadcast_date") or "") == scheduled_date
            and str(candidate.get("committee_name") or "") == committee_name
        ]
        if not candidates:
            return None
        meeting_id = str(item.get("meeting_id") or "")
        if meeting_id:
            exact = [
                candidate for candidate in candidates
                if str(candidate.get("meeting_id") or "") == meeting_id
            ]
            if exact:
                return exact[0]
        if len(candidates) == 1:
            return candidates[0]
        item_time = str(item.get("start_time") or item.get("time_text") or "")[:5]
        time_match = re.fullmatch(r"(\d{1,2}):(\d{2})", item_time)
        if not time_match:
            return None
        item_minutes = int(time_match.group(1)) * 60 + int(time_match.group(2))
        timed: list[tuple[int, dict[str, object]]] = []
        for candidate in candidates:
            candidate_match = re.match(
                r"(\d{1,2}):(\d{2})", str(candidate.get("broadcast_time") or ""),
            )
            if candidate_match:
                candidate_minutes = (
                    int(candidate_match.group(1)) * 60 + int(candidate_match.group(2))
                )
                timed.append((abs(candidate_minutes - item_minutes), candidate))
        if not timed:
            return None
        distance, candidate = min(timed, key=lambda value: value[0])
        return candidate if distance <= 240 else None

    for item in result:
        scheduled_date = str(item.get("scheduled_date") or "")
        if item.get("broadcast_scheduled"):
            item["broadcast_status"] = (
                "LIVE"
                if scheduled_date == today.isoformat()
                and bool(executive_status.get("is_live"))
                else (
                    "COMPLETED"
                    if scheduled_date < today.isoformat()
                    else "SCHEDULED"
                )
            )
            continue
        if str(item.get("schedule_kind") or "") != "위원회":
            continue
        completed = completed_candidate(item)
        if completed:
            completed_id = str(completed.get("broadcast_id") or "")
            if completed_id:
                used_ended_ids.add(completed_id)
            item["broadcast_scheduled"] = True
            item["broadcast_status"] = "COMPLETED"
            item["broadcast_source_url"] = "https://assembly.webcast.go.kr/"
            item["meeting_external_id"] = completed.get("external_id")
            continue
        if scheduled_date != today.isoformat():
            continue
        item_time = str(item.get("start_time") or item.get("time_text") or "")[:5]
        for candidate in assembly_status:
            if not isinstance(candidate, dict):
                continue
            if str(candidate.get("committee_name") or "") != str(
                item.get("committee_name") or ""
            ):
                continue
            status_text = str(candidate.get("status_text") or "")
            if not candidate.get("is_live") and "예정" not in status_text:
                continue
            time_match = re.search(r"\d{1,2}:\d{2}", status_text)
            candidate_time = time_match.group(0) if time_match else ""
            if item_time and candidate_time and item_time != candidate_time.zfill(5):
                continue
            item["broadcast_scheduled"] = True
            item["broadcast_status"] = (
                "LIVE" if candidate.get("is_live") else "SCHEDULED"
            )
            item["broadcast_source_url"] = "https://assembly.webcast.go.kr/"
            item["meeting_external_id"] = candidate.get("meeting_external_id")
            break
    return result


@app.get("/api/schedule/upcoming", tags=["schedule"])
def upcoming_schedule(days: int = 2) -> dict[str, object]:
    if not 1 <= days <= 7:
        raise HTTPException(status_code=422, detail="days must be between 1 and 7")
    return _schedule_range(days)


@app.get("/api/schedule/today", tags=["schedule"])
@app.get("/api/meetings/today", tags=["meetings"], deprecated=True)
def today_schedule() -> dict[str, object]:
    return _schedule_range(1)


@app.get("/api/schedule/calendar", tags=["schedule"])
def calendar_schedule(start: date, end: date) -> dict[str, object]:
    if end < start:
        raise HTTPException(status_code=422, detail="end must not precede start")
    if (end - start).days > 41:
        raise HTTPException(status_code=422, detail="calendar range is limited to 42 days")
    settings = get_settings()
    if not settings.database_url:
        return {
            "items": [], "count": 0, "start_date": start,
            "end_date": end, "source_status": "NOT_CONFIGURED",
        }
    try:
        with connect(settings.database_url) as connection:
            items = _insights.calendar(connection, start, end)
            completed_broadcasts = LiveRepository(
                connection,
            ).list_ended_broadcasts_for_schedule_range(start, end)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="공식 일정 저장소를 사용할 수 없습니다.",
        ) from exc
    live_status = {}
    try:
        live_status = json.loads(
            (settings.processed_data_dir / "live_status.json").read_text(
                encoding="utf-8",
            )
        )
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    items = mark_confirmed_broadcast_schedules(
        items, live_status,
        today=datetime.now(
            ZoneInfo(settings.national_assembly_timezone),
        ).date(),
        completed_broadcasts=completed_broadcasts,
    )
    return {
        "items": items,
        "count": len(items),
        "start_date": start,
        "end_date": end,
        "source_status": "OFFICIAL_DB",
    }


@app.get("/api/assembly/reference", tags=["assembly"])
def assembly_reference(response: Response) -> dict[str, object]:
    path = get_settings().processed_data_dir / "assembly_reference.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema_version") != ASSEMBLY_REFERENCE_SCHEMA:
            raise ValueError("assembly reference contract mismatch")
    except (FileNotFoundError, json.JSONDecodeError, ValueError):
        return {
            "schema_version": ASSEMBLY_REFERENCE_SCHEMA,
            "source_status": "SYNC_PENDING",
            "seat_count": 0,
            "party_seats": [],
            "election_type_seats": [],
            "gender_seats": [],
        }
    response.headers["Cache-Control"] = "public, max-age=300"
    return payload


@app.get("/api/committees/meetings", tags=["committees"])
def target_committee_meetings(limit: int = 50) -> dict[str, object]:
    if not 1 <= limit <= 200:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
    settings = get_settings()
    if not settings.database_url:
        return {"items": [], "count": 0, "source_status": "NOT_CONFIGURED"}
    snapshot = _committee_projections.current()
    def build():
        try:
            with connect(settings.database_url) as connection:
                repo = CommitteeRepository(connection)
                items = (repo.list_target_meetings(limit=limit, leaders=snapshot.leaders)
                         if snapshot else repo.list_target_meetings(limit=limit))
        except Exception as exc:
            raise HTTPException(
                status_code=503, detail="정규화 데이터베이스를 사용할 수 없습니다."
            ) from exc
        return {"items": items, "count": len(items), "source_status": "OFFICIAL"}

    return _public_json_response(('committee-meetings', limit, snapshot.version if snapshot else None),
                                 build, ttl=1800 if snapshot else 30)


@app.get("/api/executive/briefings", tags=["executive"])
def executive_briefings(
    limit: int = 10,
    ministry: str | None = None,
    q: str | None = None,
) -> dict[str, object]:
    if not 1 <= limit <= 20:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 20")
    for value in (ministry, q):
        if value is not None and (not value.strip() or len(value) > 80):
            raise HTTPException(
                status_code=422, detail="invalid executive briefing filter"
            )
    path = get_settings().processed_data_dir / "executive_briefings.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="official executive briefings have not been collected",
        ) from exc
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=503, detail="official executive briefing snapshot is invalid"
        ) from exc
    if payload.get("schema_version") != "executive-briefings.v1":
        raise HTTPException(
            status_code=503, detail="official executive briefing contract mismatch"
        )
    source_items = payload.get("items", [])[:limit]
    live_briefs = {}
    settings = get_settings()
    if settings.database_url:
        try:
            with connect(settings.database_url) as connection:
                live_briefs = ExecutiveBriefingRepository(
                    connection,
                ).live_briefs_by_official_ids(
                    item.get("news_id") for item in source_items
                )
        except Exception:  # noqa: BLE001 - optional enrichment must not hide official data
            # Official results remain available when the optional LIVE
            # enrichment store is temporarily unavailable.
            live_briefs = {}
    result = filter_executive_briefings(
        source_items, ministry=ministry, query=q,
        live_briefs_by_official_id=live_briefs,
    )
    return {
        **payload,
        **result,
        "count": result["meeting_count"],
        "unfiltered_meeting_count": len(source_items),
    }


@app.get("/api/committees/meetings/{conference_id}/transcript", tags=["committees"])
def committee_official_transcript(
    conference_id: str,
    offset: int = 0,
    limit: int = 100,
    topic: str | None = None,
    ministry: str | None = None,
) -> dict[str, object]:
    if not (
        conference_id.startswith("N")
        and conference_id[1:].isdigit()
        and len(conference_id) <= 20
    ):
        raise HTTPException(status_code=422, detail="invalid conference id")
    if offset < 0 or not 1 <= limit <= 200:
        raise HTTPException(status_code=422, detail="invalid transcript page")
    for value in (topic, ministry):
        if value is not None and (not value.strip() or len(value) > 50):
            raise HTTPException(status_code=422, detail="invalid transcript filter")
    try:
        with connect(get_settings().database_url) as connection:
            transcript = CommitteeRepository(connection).list_official_transcript(
                conference_id,
                offset=offset,
                limit=limit,
                topic=topic.strip() if topic else None,
                ministry=ministry.strip() if ministry else None,
            )
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="공식 회의록을 조회할 수 없습니다."
        ) from exc
    if transcript is None:
        raise HTTPException(
            status_code=404, detail="수집된 공식 회의록 본문이 없습니다."
        )
    return {
        **transcript,
        "count": len(transcript["items"]),
        "source_status": "OFFICIAL_SOURCE",
    }


@app.get("/api/committees/policy-flow", tags=["committees"])
def committee_policy_flow(committee: str | None = None) -> dict[str, object]:
    if committee and committee not in TARGET_COMMITTEES:
        raise HTTPException(
            status_code=422, detail="committee is outside the target scope"
        )
    snapshot = _committee_projections.current()
    def build():
        try:
            if snapshot:
                result = snapshot.flows[committee or ""]
            else:
                with connect(get_settings().database_url) as connection:
                    result = CommitteeRepository(connection).policy_flow(committee)
        except Exception as exc:
            raise HTTPException(
                status_code=503, detail="정책 흐름을 조회할 수 없습니다."
            ) from exc
        return {**result, "source_status": "OFFICIAL_TEXT_WITH_DRAFT_CLASSIFICATION"}

    return _public_json_response(('committee-policy', committee, snapshot.version if snapshot else None),
                                 build, ttl=1800 if snapshot else 30)


@app.get("/api/policy/cross-institution-flow", tags=["policy"])
def cross_institution_policy_flow(committee: str | None = None,
                                  limit: int | None = None, offset: int = 0,
                                  q: str = "") -> dict[str, object]:
    from .services.insight_pagination import insight_page
    if (limit is not None and not 1 <= limit <= 500) or offset < 0:
        raise HTTPException(status_code=422, detail="invalid pagination")
    if len(q) > 200:
        raise HTTPException(status_code=422, detail="search query exceeds 200 characters")
    if committee and committee not in TARGET_COMMITTEES:
        raise HTTPException(
            status_code=422, detail="committee is outside the target scope"
        )
    path = get_settings().processed_data_dir / "executive_briefings.json"
    try:
        source = path.read_bytes()
        with connect(get_settings().database_url) as connection:
            issues = PolicyIssueRepository(connection).specific_issue_flow()
        result = _insights.cross(source, issues, committee)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="official executive briefings have not been collected",
        ) from exc
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=503, detail="official executive briefing snapshot is invalid"
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="기관 간 정책 흐름을 조회할 수 없습니다."
        ) from exc
    return insight_page({
        **result,
        "committee_filter": committee,
        "source_status": "OFFICIAL_EXECUTIVE_WITH_SPECIFIC_REPORT_TOPIC_LINK",
    }, limit, offset, q=q)


@app.get("/api/policy/specific-issues", tags=["policy"])
def specific_policy_issues(limit: int | None = None, offset: int = 0,
                          category: str = "all", q: str = "") -> dict[str, object]:
    """Return concrete report topics, their recurrence, and transition evidence."""
    if limit is not None and not 1 <= limit <= 500:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 500")
    if offset < 0 or category not in {"all", "institution"}:
        raise HTTPException(status_code=422, detail="invalid insight page filter")
    if len(q) > 200:
        raise HTTPException(status_code=422, detail="search query exceeds 200 characters")
    try:
        with connect(get_settings().database_url) as connection:
            result = PolicyIssueRepository(connection).specific_issue_flow()
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="구체 정책 쟁점을 조회할 수 없습니다."
        ) from exc
    from .services.insight_pagination import insight_page
    return insight_page(result, limit, offset, category, q)


_ontology_snapshot_cache = OntologySnapshotCache()


@app.get("/api/policy/ontology", tags=["policy"])
def policy_ontology(background: bool = False, refresh: bool = False) -> dict[str, object]:
    """Return full metrics, or an immediate taxonomy/cached snapshot for the UI."""
    if background:
        return _ontology_snapshot_cache.get(
            _build_policy_ontology, build_meeting_topic_ontology, refresh=refresh,
        )
    return _build_policy_ontology()


def _build_policy_ontology() -> dict[str, object]:
    """Compute the original, authority-checked report projection without model calls."""
    try:
        with connect(get_settings().database_url) as connection:
            items = MeetingBriefRepository(connection).latest_all()
            live_repository = LiveRepository(connection)
            integration_repository = OfficialIntegrationRepository(connection)
            briefs = []
            structured_report_count = 0
            official_report_count = 0
            for item in items:
                context = live_repository.broadcast_official_context(
                    item["broadcast_id"]
                )
                document_id = (context or {}).get("official_document_id")
                integration = (
                    integration_repository.latest_for_brief_document(
                        item["brief_id"], document_id,
                    ) if document_id else None
                )
                brief, source = select_current_ontology_brief(
                    item, integration, document_id,
                )
                if source == "PROVISIONAL":
                    structure = TopicStructureRepository(connection).ready_current(item)
                    if structure:
                        brief = structure
                        structured_report_count += 1
                    else:
                        brief = attach_meeting_topic_groups(
                            link_tasks_to_topics(brief), recover_live_topics=True,
                        )
                briefs.append(brief)
                official_report_count += source == "OFFICIAL_INTEGRATED"
        result = build_meeting_topic_ontology(briefs)
        result["metrics"]["official_report_count"] = official_report_count
        result["metrics"]["structured_report_count"] = structured_report_count
        result["metrics"]["provisional_report_count"] = (
            len(briefs) - official_report_count
        )
        return {
            **result,
            "source_status": "CURRENT_OFFICIAL_WHEN_AVAILABLE",
            "additional_llm_calls": 0,
        }
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="온톨로지 구성을 조회할 수 없습니다."
        ) from exc


@app.get("/api/bills", tags=["bills"])
def search_bills(
    q: str | None = None,
    committee: str | None = None,
    stage: str | None = None,
    limit: int = 50,
) -> dict[str, object]:
    if not 1 <= limit <= 200:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
    if committee and committee not in TARGET_COMMITTEES:
        raise HTTPException(
            status_code=422, detail="committee is outside the target scope"
        )
    q = q.strip() if q else None
    stage = stage.strip() if stage else None
    if q and len(q) > 100:
        raise HTTPException(status_code=422, detail="q must be at most 100 characters")
    settings = get_settings()
    if not settings.database_url:
        return {"items": [], "count": 0, "source_status": "NOT_CONFIGURED"}
    try:
        with connect(settings.database_url) as connection:
            items = BillRepository(connection).search_target_bills(
                query=q,
                committee_name=committee,
                process_stage=stage,
                limit=limit,
            )
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="의안 데이터베이스를 사용할 수 없습니다."
        ) from exc
    return {"items": items, "count": len(items), "source_status": "OFFICIAL"}


@app.get("/api/live/magazine", tags=["live"])
def live_magazine(
    institution: str | None = None,
    scope: str | None = None,
    limit: int = 5,
) -> dict[str, object]:
    if institution and institution not in ALLOWED_INSTITUTIONS:
        raise HTTPException(status_code=422, detail="unsupported institution")
    if scope and len(scope) > 50:
        raise HTTPException(
            status_code=422, detail="scope must be at most 50 characters"
        )
    if not 1 <= limit <= 20:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 20")
    actual: list[dict[str, object]] = []
    review_source_status = "AVAILABLE"
    try:
        with connect(get_settings().database_url) as connection:
            actual = ReviewRepository(connection).list_magazine(
                institution=institution,
                scope=scope,
                limit=max(limit * 2, 20),
            )
    except Exception:  # noqa: BLE001 - keep the public read model available
        review_source_status = "DB_UNAVAILABLE"
    if institution:
        items = actual[:limit]
    else:
        items = []
        for target in ("EXECUTIVE", "LEGISLATURE"):
            actual_target = [item for item in actual if item["institution"] == target]
            items.extend(actual_target[:limit])
    for item in items:
        item["speaker_label"] = default_speaker_name(item.get("speaker_label"))
    return {
        "items": items,
        "count": len(items),
        "available_count": len(items),
        "rotation_ms": 5000,
        "authority_status": "PROVISIONAL",
        "review_source_status": review_source_status,
        "source": {"type": "LIVE_REVIEW"},
    }


@app.get("/api/live/status", tags=["live"])
def live_status() -> dict[str, object]:
    path = get_settings().processed_data_dir / "live_status.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="LIVE source probe has not run"
        ) from exc
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=503, detail="LIVE source snapshot is invalid"
        ) from exc
    if payload.get("schema_version") != "live-source-status.v1":
        raise HTTPException(
            status_code=503, detail="LIVE source snapshot contract mismatch"
        )
    play_by_meeting = {
        str(contract.get("meeting_external_id")): contract
        for contract in payload.get("assembly", {}).get("play_contracts", [])
        if contract.get("meeting_external_id")
    }
    for item in payload.get("assembly", {}).get("items", []):
        contract = play_by_meeting.get(str(item.get("meeting_external_id")))
        item["stream_url"] = contract.get("stream_url") if contract else None
    return payload


def _validate_live_committee(committee: str | None) -> str | None:
    if committee and not is_live_transcript_scope(committee):
        raise HTTPException(
            status_code=422, detail="committee is outside the target scope"
        )
    return committee


@app.get("/api/live/transcript/snapshot", tags=["live"])
def live_transcript_snapshot_response(
    committee: str | None = None, broadcast_id: UUID | None = None,
    broadcasts_only: bool = False,
) -> Response:
    committee = _validate_live_committee(committee)
    if broadcasts_only:
        def active_broadcasts():
            with connect(get_settings().database_url) as connection:
                result = LiveRepository(connection).active_transcript_snapshot(
                    committee, broadcast_id, broadcasts_only=True)
                for broadcast in result["broadcasts"]:
                    if broadcast.get("source_system") == "assembly.webcast.go.kr":
                        broadcast.update(meeting_metadata(broadcast.get("external_id")))
                return result
        return _public_json_response(('active-broadcasts', committee, broadcast_id), active_broadcasts, ttl=2)
    return _public_json_response(('snapshot', committee, broadcast_id),
        lambda: live_transcript_snapshot(committee, broadcast_id), ttl=2)


def live_transcript_snapshot(
    committee: str | None = None,
    broadcast_id: UUID | None = None,
) -> dict[str, object]:
    committee = _validate_live_committee(committee)
    settings = get_settings()
    try:
        with connect(settings.database_url) as connection:
            snapshot = LiveRepository(connection).active_transcript_snapshot(
                committee,
                broadcast_id=broadcast_id,
            )
            snapshot = _present_transcript(connection, snapshot)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="LIVE 자막 데이터베이스를 사용할 수 없습니다."
        ) from exc
    return {
        **snapshot,
        "authority_status": "LIVE",
        "transport": "CURSOR_POLL",
        "poll_interval_ms": 2000,
    }


@app.get("/api/live/transcript/recent", tags=["live"])
def recent_live_transcript(committee: str | None = None) -> dict[str, object]:
    committee = _validate_live_committee(committee)
    settings = get_settings()
    try:
        with connect(settings.database_url) as connection:
            snapshot = LiveRepository(connection).recent_transcript_snapshot(committee)
            snapshot = _present_transcript(connection, snapshot)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="최근 LIVE 기록을 사용할 수 없습니다."
        ) from exc
    return {
        **snapshot,
        "authority_status": "PROVISIONAL",
        "view_mode": "RECENT_REVIEW",
    }


@app.get("/api/live/broadcasts", tags=["live"])
def ended_live_broadcasts(
    committee: str | None = None,
    limit: int = 5,
    offset: int = 0,
    include_latest_content: bool = False,
    collection: str = "regular",
) -> dict[str, object]:
    if collection not in {"regular", "expansion_test"}:
        raise HTTPException(status_code=422, detail="invalid report collection")
    committee = _validate_live_committee(committee)
    if not 1 <= limit <= 20:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 20")
    if not 0 <= offset <= 1000:
        raise HTTPException(status_code=422, detail="offset must be between 0 and 1000")
    try:
        with connect(get_settings().database_url) as connection:
            items = LiveRepository(connection).list_ended_broadcasts(
                committee,
                limit=limit + 1,
                offset=offset,
                collection=collection,
            )
            has_more = len(items) > limit
            items = items[:limit]
            briefs = MeetingBriefRepository(connection).latest_summary_map(
                item["broadcast_id"] for item in items
            )
            if include_latest_content and items:
                latest_item = MeetingBriefRepository(connection).latest(
                    items[0]["broadcast_id"]
                )
                if latest_item:
                    briefs[items[0]["broadcast_id"]] = latest_item
            progresses = MeetingBriefRepository(connection).progress_map(
                item["broadcast_id"] for item in items
            )
            for item in items:
                item.update(meeting_metadata(item.get("external_id")))
                item["meeting_brief"] = _public_meeting_brief(
                    briefs.get(item["broadcast_id"]),
                    progresses.get(item["broadcast_id"]),
                    include_content=bool(include_latest_content and item is items[0]),
                )
                item["brief_status"] = (
                    item["meeting_brief"].get("brief_status")
                    if item["meeting_brief"]
                    else "PENDING"
                )
                item["brief_progress"] = (
                    item["meeting_brief"].get("brief_progress")
                    if item["meeting_brief"]
                    else None
                )
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="종료 방송 이력을 사용할 수 없습니다."
        ) from exc
    return {
        "items": items,
        "count": len(items),
        "offset": offset,
        "next_offset": offset + len(items),
        "has_more": has_more,
        "authority_status": "PROVISIONAL",
        "view_mode": "BROADCAST_HISTORY",
        "collection": collection,
    }


@app.get("/api/live/expansion-tests", tags=["live"])
def assembly_expansion_tests() -> dict[str, object]:
    """Public scope/provenance only; no credentials and no collection side effects."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    items = []
    for entry in configured_entries():
        state = ("DISABLED" if not entry["enabled"] else
                 "SCHEDULED" if now < datetime.fromisoformat(entry["capture_from"]) else
                 "EXPIRED" if now >= datetime.fromisoformat(entry["capture_until"]) else "ENABLED")
        items.append({**entry, "label": EXPANSION_LABEL, "state": state,
                      "capture_allowed": capture_allowed(entry, now)})
    return {"items": items, "count": len(items), "additional_llm_calls": 0}


@app.get("/api/live/overview", tags=["live"])
def live_collection_overview(days: int = 7) -> dict[str, object]:
    if not 1 <= days <= 30:
        raise HTTPException(status_code=422, detail="days must be between 1 and 30")
    try:
        with connect(get_settings().database_url) as connection:
            summary = SpeakerRepository(connection).collection_overview(days=days)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="LIVE 수집 현황을 사용할 수 없습니다."
        ) from exc
    return {**summary, "days": days, "authority_status": "LIVE_SOURCE_STATS"}


@app.get("/api/live/broadcasts/{broadcast_id}/speakers", tags=["live"])
def broadcast_speakers(broadcast_id: UUID) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            items = SpeakerRepository(connection).options(broadcast_id)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="화자 정보를 사용할 수 없습니다."
        ) from exc
    if not items:
        raise HTTPException(
            status_code=404, detail="방송 또는 화자 정보를 찾을 수 없습니다."
        )
    return {"items": items, "count": len(items)}


@app.put("/api/live/broadcasts/{broadcast_id}/speakers/{source_label}", tags=["live"])
def update_broadcast_speaker(
    broadcast_id: UUID,
    source_label: str,
    payload: SpeakerOverridePayload,
) -> dict[str, object]:
    source_label = source_label.strip()
    display_name = payload.display_name.strip()
    if not source_label or len(source_label) > 80 or not display_name:
        raise HTTPException(status_code=422, detail="invalid speaker label")
    try:
        with connect(get_settings().database_url) as connection:
            item = SpeakerRepository(connection).set_override(
                broadcast_id,
                source_label,
                display_name,
            )
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="화자 이름을 저장할 수 없습니다."
        ) from exc
    if item is None:
        raise HTTPException(
            status_code=404, detail="해당 방송의 화자 코드를 찾을 수 없습니다."
        )
    return {**item, "effective_display_name": display_name, "overridden": True}


@app.delete(
    "/api/live/broadcasts/{broadcast_id}/speakers/{source_label}", tags=["live"]
)
def reset_broadcast_speaker(broadcast_id: UUID, source_label: str) -> dict[str, object]:
    source_label = source_label.strip()
    if not source_label or len(source_label) > 80:
        raise HTTPException(status_code=422, detail="invalid speaker label")
    try:
        with connect(get_settings().database_url) as connection:
            deleted = SpeakerRepository(connection).delete_override(
                broadcast_id,
                source_label,
            )
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="화자 이름을 초기화할 수 없습니다."
        ) from exc
    return {
        "source_speaker_label": source_label,
        "effective_display_name": default_speaker_name(source_label),
        "overridden": False,
        "deleted": deleted,
    }


@app.get("/api/live/broadcasts/{broadcast_id}/transcript", tags=["live"])
def ended_live_broadcast_transcript(broadcast_id: UUID) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            repository = LiveRepository(connection)
            snapshot = repository.ended_transcript_snapshot(broadcast_id)
            official_context = repository.broadcast_official_context(broadcast_id)
            revision_ids = [
                segment["revision_id"] for segment in snapshot["segments"]
            ]
            document_id = (official_context or {}).get("official_document_id")
            reconciliations = repository.broadcast_reconciliation_details(
                broadcast_id, official_document_id=document_id,
                revision_ids=revision_ids,
            )
            part_reconciliations = repository.broadcast_part_reconciliation_details(
                broadcast_id, official_document_id=document_id,
                revision_ids=revision_ids,
            )
            for segment in snapshot["segments"]:
                segment["official_reconciliation"] = reconciliations.get(
                    segment["revision_id"]
                )
                segment["source_part_reconciliations"] = part_reconciliations.get(
                    segment["revision_id"], {}
                )
            snapshot = _present_transcript(connection, snapshot)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="종료 방송 기록을 사용할 수 없습니다."
        ) from exc
    if not snapshot["broadcasts"]:
        raise HTTPException(
            status_code=404, detail="종료 방송 기록을 찾을 수 없습니다."
        )
    return {
        **snapshot,
        "official_context": official_context,
        "authority_status": "PROVISIONAL",
        "view_mode": "ENDED_REVIEW",
    }


@app.get("/api/live/broadcasts/{broadcast_id}/brief", tags=["live"])
def ended_live_broadcast_brief_response(broadcast_id: UUID, screen: bool = False) -> Response:
    body = _brief_projections.get(get_settings().database_url, broadcast_id,
                                  ended_live_broadcast_brief, screen=screen)
    if body is not None:
        return Response(body, media_type="application/json", headers={"Cache-Control": "no-store"})
    if screen:
        from .services.report_presentation import report_screen_record
        return _public_json_response(('brief-screen', broadcast_id),
            lambda: report_screen_record(ended_live_broadcast_brief(broadcast_id)), ttl=5)
    return _public_json_response(('brief', broadcast_id),
        lambda: ended_live_broadcast_brief(broadcast_id), ttl=5)


@app.get("/api/live/broadcasts/{broadcast_id}/brief/source-supplement", tags=["live"])
def meeting_report_source_supplement(broadcast_id: UUID, structure_id: UUID) -> dict:
    from .services.meeting_brief import meeting_transcript_hash
    from .services.transcript_presentation import apply_speaker_overrides, group_transcript_segments
    with connect(get_settings().database_url) as c:
        row = c.execute("""SELECT b.source_last_event_cursor,b.transcript_hash,s.source_snapshot
            FROM meeting_topic_structures s JOIN meeting_briefs b ON b.id=s.meeting_brief_id
            JOIN live_broadcasts l ON l.id=b.broadcast_id
            WHERE s.id=%s AND b.broadcast_id=%s AND s.status='READY' AND l.institution='LEGISLATURE'""",
            (structure_id, broadcast_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="해당 회의의 구조화 버전을 찾을 수 없습니다.")
        cursor, expected_hash, snapshot = row
        from .db.caption_policy import transcript_source
        rows = c.execute(f"""SELECT DISTINCT ON (r.segment_id) r.segment_id,r.id,r.event_cursor,s.source_segment_id,
              r.received_at,r.text,r.speaker_label,r.is_final,r.source_payload->'speaker_segments'
            FROM transcript_segments s JOIN transcript_segment_revisions r ON r.segment_id=s.id
            JOIN live_broadcasts b ON b.id=s.broadcast_id
            WHERE s.broadcast_id=%s AND r.event_cursor<=%s AND {transcript_source('b', 's')}
            ORDER BY r.segment_id,r.event_cursor DESC""",
            (broadcast_id, cursor))
        keys = ('segment_id','revision_id','cursor','source_segment_id','received_at','text','speaker_label','is_final','source_speaker_segments')
        segments = [{**dict(zip(keys, r)), 'broadcast_id': broadcast_id} for r in rows]
        turns = group_transcript_segments(apply_speaker_overrides(segments, {}))
        if meeting_transcript_hash(turns) != expected_hash or expected_hash != snapshot.get('transcript_hash'):
            raise HTTPException(status_code=409, detail="보고서 작성 시점의 자막과 원문을 대조할 수 없습니다.")
        represented = {a['evidence_id'] for a in snapshot['atoms']}
        fields = ('utterance_id', 'content_hash', 'speaker_label', 'text', 'start_at', 'segment_count')
        return {'authority_status': 'PROVISIONAL', 'structure_id': structure_id,
                'items': [{k: t[k] for k in fields} for t in turns if t['utterance_id'] not in represented]}


def ended_live_broadcast_brief(broadcast_id: UUID) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            repository = MeetingBriefRepository(connection)
            item = repository.latest(broadcast_id)
            structure = TopicStructureRepository(connection).ready_current(item) if item else None
            structure_progress = TopicStructureRepository(connection).progress(item) if item else None
            progress = repository.progress(broadcast_id)
            official_context = LiveRepository(connection).broadcast_official_context(
                broadcast_id
            )
            institution_row = connection.execute(
                "SELECT institution, external_id FROM live_broadcasts WHERE id = %s", (broadcast_id,)
            ).fetchone()
            is_legislature = bool(institution_row and institution_row[0] == "LEGISLATURE")
            current_document_id = (official_context or {}).get("official_document_id")
            integration_repository = OfficialIntegrationRepository(connection)
            integration = (
                integration_repository.latest_for_brief_document(
                    item["brief_id"], current_document_id,
                )
                if item and current_document_id
                else integration_repository.latest_for_brief(item["brief_id"])
                if item and official_context is None
                else None
            )
            integration_deferred = bool(
                integration
                and (integration.get("usage_metadata") or {}).get("reuse_reason")
                    == "TEMPORARY_UPDATE_DEFERRED"
            )
            official_change_report = (
                OfficialChangeReportRepository(connection).latest(integration["integration_id"])
                if integration and integration.get("integration_id")
                and not integration_deferred
                and (integration.get("usage_metadata") or {}).get("comparison_mode")
                    != "SOURCE_ONLY_TIMEOUT"
                else None
            )
            speaker_sources = []
            detail_official_rows = []
            detail_snapshot = None
            detail_source_matches = []
            if (
                integration and integration.get("status") == "READY"
                and not integration_deferred and current_document_id
            ):
                source_ids = list(dict.fromkeys(
                    str(value)
                    for topic in (integration.get("integrated_brief") or {}).get("topics") or []
                    for point in topic.get("speaker_points") or []
                    for value in point.get("official_evidence_ids") or []
                    if value
                ))
                speaker_sources = official_evidence_items(
                    connection, source_ids, document_id=current_document_id,
                )
                if is_legislature and structure:
                    detail_snapshot = TopicStructureRepository(connection).snapshot(
                        structure['topic_structure']['revision_id'],
                    )
                    detail_source_matches = LiveRepository(connection).snapshot_official_source_matches(
                        broadcast_id, current_document_id, detail_snapshot or {},
                    )
                    detail_official_rows = LiveRepository(connection).broadcast_official_material(
                        broadcast_id, document_id=current_document_id,
                    ).get("utterances") or []
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="회의 결과 브리프를 사용할 수 없습니다."
        ) from exc
    public = _public_meeting_brief(item, progress)
    if not public:
        raise HTTPException(
            status_code=404, detail="생성된 회의 결과 브리프가 없습니다."
        )
    if (
        integration
        and integration.get("status") == "READY"
        and (integration.get("usage_metadata") or {}).get("reuse_reason")
            != "TEMPORARY_UPDATE_DEFERRED"
        and integration.get("meeting_brief_id") == public.get("brief_id")
        and (
            not (official_context or {}).get("official_document_id")
            or integration.get("official_document_id")
                == (official_context or {}).get("official_document_id")
        )
    ):
        provisional_brief = public["brief"]
        integrated_brief = attach_official_evidence_from_changes(
            integration.get("integrated_brief") or provisional_brief,
            integration.get("changes") or [],
        )
        for field in (
            "meeting_session_version",
            "meeting_session_count",
            "meeting_sessions",
            "live_topic_assignment",
        ):
            if field in provisional_brief:
                integrated_brief[field] = provisional_brief[field]
        lineage = provisional_brief.get("live_topic_lineage")
        if lineage:
            integrated_brief["live_topic_lineage"] = lineage
            lineage_ids = {
                str(topic.get("id") or ""): topic.get("live_topic_cluster_ids") or []
                for topic in provisional_brief.get("topics") or []
            }
            for topic in integrated_brief.get("topics") or []:
                topic_id = str(topic.get("id") or "")
                if topic_id in lineage_ids:
                    topic["live_topic_cluster_ids"] = lineage_ids[topic_id]
        public["provisional_brief"] = provisional_brief
        prepared_official = present_brief_speaker_references(
            attach_meeting_topic_groups(link_tasks_to_topics(integrated_brief)),
            provisional_brief,
            neutralize_topic_summaries=True,
        )
        public["official_brief"], source_stats = source_first_speaker_points(
            prepared_official, speaker_sources,
        )
        public["official_speaker_stats"] = source_stats
        # Once comparison is ready, the current report uses its official read
        # model. The saved LIVE/STT result remains available for comparison.
        public["brief"] = public["official_brief"]
        public["default_brief_view"] = "OFFICIAL"
        public["official_integration"] = {
            "status": integration["status"],
            "integration_version": integration["integration_version"],
            "official_document_id": integration["official_document_id"],
            "change_count": len(integration.get("changes") or []),
            "changes": integration.get("changes") or [],
            "speaker_stats": integration.get("speaker_stats") or {},
            "comparison_mode": (integration.get("usage_metadata") or {}).get(
                "comparison_mode", "MODEL_REVIEWED"
            ),
            "generated_at": integration["generated_at"],
        }
    else:
        public["brief"] = attach_meeting_topic_groups(
            link_tasks_to_topics(public["brief"]), recover_live_topics=True,
        )
        if is_legislature:
            public["brief"] = present_brief_speaker_references(
                overlay_confirmed_brief_speakers(
                    public["brief"], {"topics": []},
                ),
            )
        public["official_integration"] = {
            "status": (
                "WAITING"
                if not integration or integration_deferred
                else integration.get("status")
            ),
            "change_count": 0,
            "changes": [],
        }
    if official_change_report:
        public["official_change_report"] = {
            "status": official_change_report.get("status"),
            "provider": official_change_report.get("provider"),
            "model": official_change_report.get("model"),
            "report": official_change_report.get("report") or {},
            "generated_at": official_change_report.get("generated_at"),
            "updated_at": official_change_report.get("updated_at"),
        }
    else:
        public["official_change_report"] = {
            "status": (
                "PENDING" if public["official_integration"].get("status") == "READY"
                and public["official_integration"].get("comparison_mode")
                    != "SOURCE_ONLY_TIMEOUT" else "NOT_APPLICABLE"
            ),
            "report": {},
        }
    public["official_context"] = official_context
    public["structure_progress"] = structure_progress
    if structure:
        public["structured_brief"] = structure
        from .services.live_topic_resolution import build_live_topic_resolution
        public["live_topic_resolution"] = build_live_topic_resolution(
            public["brief"], structure, public.get("brief_id"),
        )
        if is_legislature and public.get("official_brief") and detail_official_rows:
            from .services.official_structured_presentation import official_structured_view
            public["official_comparison_brief"] = public["official_brief"]
            public["official_brief"] = official_structured_view(
                public["official_brief"], structure, public.get("brief_id"),
                detail_official_rows, (integration or {}).get("changes") or [],
                snapshot=detail_snapshot, source_matches=detail_source_matches,
            )
            public["brief"] = public["official_brief"]
        if public.get("default_brief_view") != "OFFICIAL":
            public["provisional_brief"] = public["brief"]
            public["brief"] = structure
            public["default_brief_view"] = "STRUCTURED"
    from .services.report_presentation import narrative_projection
    seen_briefs = set()
    for field in ("brief", "provisional_brief", "official_brief", "structured_brief"):
        displayed = public.get(field)
        if isinstance(displayed, dict) and id(displayed) not in seen_briefs:
            seen_briefs.add(id(displayed))
            displayed["report_summary"] = narrative_projection(displayed)
    if institution_row and len(institution_row) > 1 and is_legislature:
        public.update(meeting_metadata(institution_row[1]))
    return public


def _meeting_brief_markdown(record: dict[str, object]) -> str:
    brief = dict(record.get("brief") or {})
    if not brief.get("topic_structure") and not brief.get("report_summary"):
        brief = attach_meeting_topic_groups(link_tasks_to_topics(brief))
    def task_review_note(task: dict[str, object]) -> str:
        # Preserve explicit source-review holds in exported documents as well as
        # online views. A saved task or evidence ID is not a verified commitment.
        if task.get("topic_link_status") == "REVIEW_REQUIRED":
            return " · [근거 대조 필요 · 후속조치 확정 아님]"
        return ""

    integration = dict(record.get("official_integration") or {})
    lines = [
        f"# {brief.get('headline') or '회의 결과'}",
        "",
        f"> 자료 상태: {record.get('authority_status') or 'PROVISIONAL'} · "
        f"기초 보고서 저장 시각: {record.get('generated_at') or '-'}",
        "",
        str(brief.get("summary") or "저장된 요약이 없습니다."),
        "",
        "## 주요 논의 주제",
        "",
    ]
    if integration.get("comparison_mode") == "SOURCE_ONLY_TIMEOUT":
        lines[4:4] = [
            "> 공식 회의록 발언·화자 반영 · 주제 요약은 LIVE 초안 기반(내용 대조 지연)",
            "",
        ]
    from .services.report_presentation import narrative_projection
    narrative = narrative_projection(brief)
    if narrative is not None:
        lines.extend(("> AI 요약 · 잠정 — 공식 근거의 자료 상태와 구분됩니다.", ""))
        summary_by_id = {t['id']: t for t in narrative.get('topics', [])}
        for group in narrative.get('topic_groups', []):
            lines.extend((f"### {group['title']}", ""))
            for topic_id in group['topic_ids']:
                topic = summary_by_id[topic_id]
                lines.extend((f"#### {topic['title']}", "", topic['summary'], ""))
                lines.extend(f"- {p['summary']}" for p in topic.get('speaker_points', []))
                for task in brief.get('tasks', []):
                    if task['id'] in topic.get('task_ids', []):
                        owners = ', '.join(task.get('ministries') or [])
                        lines.append(f"- **과제**: {task['title']}" + (f" · {owners}" if owners else "") + task_review_note(task))
                lines.append("")
        if not narrative.get("topics"):
            lines.extend(("AI 주요 논의 요약 생성 대기 중입니다.", ""))
        lines.extend(("<details>", "<summary>세부 쟁점과 근거 원문</summary>", ""))
    detailed_topics = brief.get("topics") or []
    topic_by_id = {
        str(topic.get("id")): topic for topic in detailed_topics if topic.get("id")
    }
    topic_groups = brief.get("topic_groups") or [
        {
            "title": topic.get("title") or "주제",
            "summary": topic.get("summary") or "",
            "topic_ids": [str(topic.get("id"))],
        }
        for topic in detailed_topics
    ]
    for group in topic_groups:
        lines.extend(
            (
                f"### {group.get('title') or '대상 주제'}",
                "",
                str(group.get("summary") or ""),
                "",
            )
        )
        for topic_id in group.get("topic_ids") or []:
            topic = topic_by_id.get(str(topic_id))
            if not topic:
                continue
            lines.extend(
                (
                    f"#### {topic.get('title') or '세부 쟁점'}",
                    "",
                    str(topic.get("summary") or ""),
                    "",
                )
            )
            if topic.get("coverage_origin") == "LIVE_TOPIC_SUPPLEMENT":
                lines.extend(("> 실시간 근거로 복원한 보완 쟁점 · 잠정 · 공식 원문 대조 필요", ""))
            for point in topic.get("speaker_points") or []:
                lines.append(
                    f"- {'[근거 원문] ' if point.get('summary_kind') == 'SOURCE_QUOTE' else ''}{point.get('speaker_label') or '화자 확인 중'}: "
                    f"{point.get('summary') or ''}"
                )
            if topic.get("speaker_points"):
                lines.append("")
    if narrative is not None:
        lines.extend(("</details>", ""))
    lineage = brief.get("live_topic_lineage") or {}
    resolution = record.get("live_topic_resolution") or {}
    if resolution:
        lines.extend((
            "## 실시간 논의 재구조화 연결 · AI 잠정", "",
            f"- 전체 {resolution['cluster_count']}묶음 · 쟁점 연결 {resolution.get('linked_cluster_count', resolution['linked_count'])} · "
            f"절차 {resolution['procedural_count']} · 추가 연결 확인 {resolution.get('pending_review_count', resolution['review_count'])} · "
            f"재검토 후 원문 불명확 {resolution.get('source_limited_cluster_count', 0)}묶음 "
            f"({resolution.get('source_limited_evidence_count', 0)}건)",
            f"- 기존 요약의 연결 확인 {resolution['legacy_pending_count']}묶음 중 "
            f"구조화 연결 {resolution['legacy_pending_linked_count']} · "
            f"절차 {resolution['legacy_pending_procedural_count']} · "
            f"추가 연결 확인 {resolution.get('legacy_pending_active_review_count', resolution['legacy_pending_review_count'])} · "
            f"재검토 후 원문 불명확 {resolution.get('legacy_pending_source_limited_count', 0)}묶음",
            "- 저장된 LIVE 원문 기반 잠정 연결이며 공식 요약·공식 근거의 연결 상태는 아래에 보존합니다.", "",
        ))
    if lineage.get("cluster_count") and not (resolution and brief.get("topic_structure")):
        lines.extend(
            (
                "## 대조 당시 실시간 주제 연결 이력" if resolution else "## 실시간 주제 계보",
                "",
                *( ["아래는 보존된 이전 연결 이력입니다. 현재 처리 결과는 위의 재구조화 연결 내역을 참고하세요.", ""] if resolution else [] ),
                f"- 전체 {lineage.get('cluster_count') or 0}묶음 · "
                f"연결 {lineage.get('mapped_cluster_count') or 0} · "
                f"교차 {lineage.get('ambiguous_cluster_count') or 0} · "
                f"미연결 {lineage.get('unmapped_cluster_count') or 0}",
                "",
            )
        )
        unmapped = [
            cluster
            for cluster in lineage.get("clusters") or []
            if cluster.get("mapping_status") == "UNMAPPED"
        ]
        if unmapped:
            lines.append("### 당시 상위 주제 연결 보류 항목 (보존 이력)" if resolution
                         else "### 최종 상위 주제에 포함되지 않은 실시간 논의")
            lines.append("")
            lines.extend(
                f"- {cluster.get('title') or '제목 확인 필요'}" for cluster in unmapped
            )
            lines.append("")
    lines.extend(("## 도출 과제", ""))
    tasks = [
        task for task in brief.get("tasks") or [] if task.get("status") != "RESOLVED"
    ]
    if not tasks:
        lines.append("- 확인된 미해결 과제가 없습니다.")
    displayed_tasks = set()
    for group in brief.get("topic_groups") or []:
        topic_ids = set(group.get("topic_ids") or [])
        matched = [t for t in tasks if t.get("topic_id") in topic_ids
                   or topic_ids.intersection(t.get("related_topic_ids") or [])]
        if not matched:
            continue
        lines.extend((f"### {group.get('title') or '대상 주제'}", ""))
        for task in matched:
            displayed_tasks.add(str(task.get("id")))
            ministries = ", ".join(task.get("ministries") or []) or "담당 부처 미확정"
            lines.append(f"- {task.get('title') or '과제'} ({ministries})" + task_review_note(task))
        lines.append("")
    remaining_tasks = [t for t in tasks if str(t.get("id")) not in displayed_tasks]
    if remaining_tasks:
        lines.extend(("### 주제 연결 확인 필요", ""))
        for task in remaining_tasks:
            ministries = ", ".join(task.get("ministries") or []) or "담당 부처 미확정"
            lines.append(f"- {task.get('title') or '과제'} ({ministries})" + task_review_note(task))
    lines.extend(("", "## 공식자료 반영", ""))
    if integration.get("status") == "READY":
        lines.append(
            f"- 공식자료 통합 완료 · 의미 있는 변경 {integration.get('change_count') or 0}건"
        )
    else:
        lines.append("- 공식자료 대기 또는 통합 진행 중")
    lines.extend(
        (
            "",
            "---",
            "이 문서는 저장된 회의 결과와 근거로 생성했으며 추가 LLM 호출을 사용하지 않았습니다.",
            "",
        )
    )
    if record.get("is_expansion_test"):
        lines[2:2] = ["> 확장성 테스트용 · 설정 기반 위원회 확장 검증 자료", ""]
    return "\n".join(lines)


@app.get("/api/live/broadcasts/{broadcast_id}/brief.md", tags=["live"])
def ended_live_broadcast_brief_markdown(broadcast_id: UUID, view: str | None = None) -> Response:
    record = ended_live_broadcast_brief(broadcast_id)
    if view == "structured" and record.get("structured_brief"):
        record["brief"] = record["structured_brief"]
        record["authority_status"] = "PROVISIONAL"
    elif view == "provisional" and record.get("provisional_brief"):
        record["brief"] = record["provisional_brief"]
    return Response(
        content=_meeting_brief_markdown(record),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="meeting-{broadcast_id}.md"',
            "X-LLM-Calls": "0",
        },
    )


@app.get("/api/live/broadcasts/{broadcast_id}/brief/official", tags=["live"])
def ended_live_broadcast_brief_official(broadcast_id: UUID) -> dict[str, object]:
    """Return official material and conservative links to the LIVE brief."""
    try:
        with connect(get_settings().database_url) as connection:
            live_repository = LiveRepository(connection)
            context = live_repository.broadcast_official_context(broadcast_id)
            material = live_repository.broadcast_official_material(
                broadcast_id,
                document_id=(context or {}).get("official_document_id"),
            )
            live_brief = MeetingBriefRepository(connection).latest(broadcast_id)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="공식 자료 매칭 상태를 사용할 수 없습니다."
        ) from exc
    if context is None:
        raise HTTPException(
            status_code=404, detail="종료 방송 기록을 찾을 수 없습니다."
        )
    published = context.get("official_status") == "PUBLISHED"
    matched = int(context.get("matched_segment_count") or 0)
    final = int(context.get("final_segment_count") or 0)
    document = material.get("document")
    if live_brief:
        live_brief = {
            **live_brief,
            "brief": link_tasks_to_topics(live_brief.get("brief") or {}),
        }
    integration = (
        build_official_brief_integration(
            live_brief,
            material.get("utterances") or [],
        )
        if document
        else None
    )
    indexed = bool(integration and integration["summary"]["official_policy_utterances"])
    status = (
        "INTEGRATED"
        if published and indexed
        else "PUBLISHED"
        if published
        else "WAITING"
    )
    return {
        "broadcast_id": broadcast_id,
        "status": status,
        "message": (
            "LIVE 분석과 공식 회의록의 관련 근거를 연결했습니다."
            if status == "INTEGRATED"
            else "공식 자료는 발행되었으며 발언 분류를 준비하고 있습니다."
            if published
            else "공식 회의록이 발행되면 LIVE 저장본과 자동으로 연결합니다."
        ),
        "match_rate": round(matched / final * 100, 1) if final else 0.0,
        "exact_match": {
            "matched_segments": matched,
            "final_segments": final,
            "method": "EXACT_NORMALIZED_SUBSTRING",
        },
        "context": context,
        "document": document,
        "integration": integration,
        "authority_status": (
            (document or {}).get("authority_status")
            or context.get("official_authority_status")
            or ("OFFICIAL" if published else "PROVISIONAL")
        ),
    }


@app.get("/api/live/broadcasts/{broadcast_id}/official-utterances", tags=["live"])
def ended_official_utterances(
    broadcast_id: UUID, offset: int = 0, limit: int = 40, q: str = "",
) -> dict[str, object]:
    if offset < 0 or not 1 <= limit <= 100 or len(q) > 80:
        raise HTTPException(status_code=422, detail="invalid official utterance page")
    try:
        with connect(get_settings().database_url) as connection:
            repository = LiveRepository(connection)
            context = repository.broadcast_official_context(broadcast_id)
            document_id = (context or {}).get("official_document_id")
            if not document_id:
                raise HTTPException(
                    status_code=404, detail="현재 공식 회의록이 없습니다."
                )
            result = repository.official_utterance_page(
                document_id, offset=offset, limit=limit, query=q,
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="공식 발언을 사용할 수 없습니다."
        ) from exc
    return {
        **result, "broadcast_id": broadcast_id,
        "official_document_id": document_id,
        "authority_status": context.get("official_authority_status"),
        "publication_stage": context.get("publication_stage"),
        "source": "OFFICIAL_TRANSCRIPT_UTTERANCE",
    }


@app.get("/api/live/broadcasts/{broadcast_id}/brief/evidence", tags=["live"])
def ended_live_broadcast_brief_evidence(
    broadcast_id: UUID,
    entity_type: str,
    entity_id: str,
    view: str | None = None,
    cited_spans: bool = False,
) -> dict[str, object]:
    if view not in {None, "official", "structured", "provisional"}:
        raise HTTPException(status_code=422, detail="unsupported brief view")
    if entity_type not in {
        "topic", "topic_group", "task", "speaker", "live_topic_cluster", "structure_review", "summary_topic", "summary_speaker",
    }:
        raise HTTPException(status_code=422, detail="unsupported evidence entity type")
    if not entity_id or len(entity_id) > 80:
        raise HTTPException(status_code=422, detail="invalid evidence entity id")
    try:
        with connect(get_settings().database_url) as connection:
            repository = MeetingBriefRepository(connection)
            brief = repository.latest(broadcast_id)
            if not brief:
                raise HTTPException(
                    status_code=404, detail="회의 결과 브리프가 없습니다."
                )
            live_repository = LiveRepository(connection)
            official_context = live_repository.broadcast_official_context(broadcast_id)
            current_document_id = (official_context or {}).get("official_document_id")
            integration = (
                OfficialIntegrationRepository(connection).latest_for_brief_document(
                    brief["brief_id"], current_document_id,
                )
                if current_document_id else None
            )
            evidence_brief = (
                integration.get("integrated_brief")
                if integration and integration.get("status") == "READY"
                else brief.get("brief") or {}
            )
            is_structured = entity_id.startswith("structured-") or entity_type in {"summary_topic", "summary_speaker"}
            detail_material = None
            source_snapshot = None
            detail_source_matches = []
            if is_structured:
                evidence_brief = TopicStructureRepository(connection).ready_current(brief)
                if not evidence_brief:
                    raise HTTPException(status_code=404, detail="현재 구조화 버전이 없습니다.")
                if view == "official" and integration and integration.get("status") == "READY":
                    from .services.official_structured_presentation import official_structured_view
                    detail_material = live_repository.broadcast_official_material(
                        broadcast_id, document_id=current_document_id,
                    )
                    comparison = attach_meeting_topic_groups(link_tasks_to_topics(
                        attach_official_evidence_from_changes(
                            integration.get("integrated_brief") or {}, integration.get("changes") or [],
                        ),
                    ))
                    source_snapshot = TopicStructureRepository(connection).snapshot(
                        evidence_brief['topic_structure']['revision_id'],
                    )
                    detail_source_matches = live_repository.snapshot_official_source_matches(
                        broadcast_id, current_document_id, source_snapshot or {},
                    )
                    evidence_brief = official_structured_view(
                        comparison, evidence_brief, brief["brief_id"],
                        detail_material.get("utterances") or [], integration.get("changes") or [],
                        snapshot=source_snapshot,
                        source_matches=detail_source_matches,
                    )
                integration = None
            if integration and integration.get("status") == "READY":
                evidence_brief = attach_official_evidence_from_changes(
                    evidence_brief,
                    integration.get("changes") or [],
                )
            if not is_structured:
                evidence_brief = attach_meeting_topic_groups(
                    link_tasks_to_topics(evidence_brief),
                    recover_live_topics=not (integration and integration.get("status") == "READY"),
                )
            if integration and integration.get("status") == "READY":
                point_source_ids = list(dict.fromkeys(
                    str(value)
                    for topic in evidence_brief.get("topics") or []
                    for point in topic.get("speaker_points") or []
                    for value in point.get("official_evidence_ids") or []
                    if value
                ))
                evidence_brief, _ = source_first_speaker_points(
                    evidence_brief,
                    official_evidence_items(
                        connection, point_source_ids,
                        document_id=current_document_id,
                    ),
                )
            group_topic_ids: list[str] = []
            if entity_type in {"summary_topic", "summary_speaker"}:
                summary_topics = evidence_brief.get("report_summary", {}).get("topics", [])
                entities = summary_topics if entity_type == "summary_topic" else [
                    p for t in summary_topics for p in t.get("speaker_points", [])]
                topic = next((t for t in entities
                              if t["id"] == entity_id), None)
                if not topic:
                    raise HTTPException(status_code=404, detail="요약 주제를 찾을 수 없습니다.")
                citation_entity = topic
                evidence_ids = list(topic.get("evidence_ids") or [])
                official_ids = list(topic.get("official_evidence_ids") or [])
            elif entity_type == "topic_group":
                group = next(
                    (
                        value for value in evidence_brief.get("topic_groups") or []
                        if str(value.get("id")) == entity_id
                    ),
                    None,
                )
                if not group:
                    raise HTTPException(
                        status_code=404, detail="대상 주제를 찾을 수 없습니다."
                    )
                group_topic_ids = [str(value) for value in group.get("topic_ids") or []]
                citation_entity = group
                evidence_ids = [str(value) for value in group.get("evidence_ids") or []]
                official_ids = []
                for topic_id in group_topic_ids:
                    for value in official_evidence_ids(
                        evidence_brief, "topic", topic_id
                    ):
                        if value not in official_ids:
                            official_ids.append(value)
            else:
                citation_entity = None
                evidence_ids = repository.evidence_ids(
                    {"brief": evidence_brief}, entity_type, entity_id
                )
                official_ids = official_evidence_ids(
                    evidence_brief, entity_type, entity_id
                )
            if citation_entity and cited_spans and view == 'structured' and evidence_brief.get('topic_structure'):
                from .services.report_presentation import cited_summary_excerpts
                source_snapshot = TopicStructureRepository(connection).snapshot(
                    evidence_brief['topic_structure']['revision_id'])
                excerpts = cited_summary_excerpts(evidence_brief, source_snapshot, citation_entity, entity_type=entity_type)
                if excerpts:
                    return {'broadcast_id': broadcast_id, 'entity_type': entity_type, 'entity_id': entity_id,
                            'source': 'LIVE_CITED_SPAN', 'authority_status': 'PROVISIONAL',
                            'items': excerpts, 'count': len(excerpts)}
            if not evidence_ids and not official_ids:
                raise HTTPException(
                    status_code=404, detail="연결된 근거 발언이 없습니다."
                )
            live_utterances = []
            if is_structured:
                source_snapshot = source_snapshot or TopicStructureRepository(connection).snapshot(
                    evidence_brief['topic_structure']['revision_id'],
                )
                live_utterances = snapshot_evidence_items(source_snapshot, evidence_ids)
            elif evidence_ids:
                snapshot = live_repository.ended_transcript_snapshot(broadcast_id)
                revision_ids = [
                    segment["revision_id"] for segment in snapshot["segments"]
                ]
                reconciliations = live_repository.broadcast_reconciliation_details(
                    broadcast_id, official_document_id=current_document_id,
                    revision_ids=revision_ids,
                )
                part_reconciliations = (
                    live_repository.broadcast_part_reconciliation_details(
                        broadcast_id, official_document_id=current_document_id,
                        revision_ids=revision_ids,
                    )
                )
                for segment in snapshot["segments"]:
                    segment["official_reconciliation"] = reconciliations.get(
                        segment["revision_id"]
                    )
                    segment["source_part_reconciliations"] = part_reconciliations.get(
                        segment["revision_id"], {}
                    )
                snapshot = _present_transcript(
                    connection,
                    snapshot,
                    official_speakers=False,
                )
                evidence_set = set(evidence_ids)
                live_utterances = [
                    item
                    for item in snapshot["utterances"]
                    if evidence_set.intersection(
                        {
                            str(item.get("utterance_id") or ""),
                            *(str(value) for value in item.get("segment_ids") or []),
                        }
                    )
                ]
            official_utterances = (
                official_evidence_items(
                    connection, official_ids, document_id=current_document_id,
                )
                if official_ids
                else []
            )
            material = detail_material or live_repository.broadcast_official_material(
                broadcast_id, document_id=current_document_id,
            )
            document = material.get("document") or {}
            current_official_rows = list(material.get("utterances") or [])
            if is_structured and view == "official":
                from .services.official_structured_presentation import present_structured_source_speakers
                live_utterances = present_structured_source_speakers(live_utterances, current_official_rows)
            current_official_ids = [
                value
                for value in official_ids
                if any(
                    str(row.get("utterance_id")) == str(value)
                    for row in current_official_rows
                )
            ]
            # Persisted official IDs are the reviewed source of truth.  Only
            # run the broader deterministic matcher as a fallback; otherwise
            # generic legal terms can pull unrelated nearby speeches into a
            # newly-added official topic.
            if (
                entity_type in {"topic", "topic_group", "task"}
                and not is_structured
                and current_official_rows
                and not current_official_ids
            ):
                related = build_official_brief_integration(
                    {"brief": evidence_brief},
                    current_official_rows,
                )
                collection = (
                    related.get("topics", [])
                    if entity_type in {"topic", "topic_group"}
                    else related.get("tasks", [])
                )
                target_ids = (
                    set(group_topic_ids)
                    if entity_type == "topic_group"
                    else {entity_id}
                )
                entities = [
                    value for value in collection
                    if str(value.get("id")) in target_ids
                ]
                for entity in entities:
                    for record in entity.get("official_evidence", []):
                        value = str(record.get("utterance_id") or "")
                        if value and value not in current_official_ids:
                            current_official_ids.append(value)
            official_presentations = (
                build_official_evidence_presentations(
                    live_utterances,
                    current_official_rows,
                    current_official_ids,
                    publication_stage=str(
                        document.get("publication_stage") or "UNKNOWN"
                    ),
                    authority_status=str(
                        document.get("authority_status") or "PROVISIONAL"
                    ),
                )
                if current_official_rows and not is_structured
                else []
            )
            if is_structured and view == "official":
                from .services.official_structured_presentation import structured_official_comparisons
                official_utterances = structured_official_comparisons(
                    live_utterances, detail_source_matches, current_official_rows,
                    current_official_ids,
                    publication_stage=str(document.get("publication_stage") or "UNKNOWN"),
                    authority_status=str(document.get("authority_status") or "PROVISIONAL"),
                )
            utterances = (
                live_utterances if is_structured
                else official_presentations or live_utterances or official_utterances
            )
            # A separate committee sitting embedded in an audit may confirm a few
            # statements. Never present that sitting as the official audit report.
            excerpt_sources = []
            if is_structured and not current_document_id and live_utterances:
                from .services.publication_identity import excerpt_items
                excerpt_sources = excerpt_items(connection, broadcast_id, live_utterances)
            direct_task_spans = []
            if is_structured and entity_type == "task":
                from .services.task_source_links import verified_task_spans
                task = next((t for t in evidence_brief.get("tasks", []) if t["id"] == entity_id), {})
                direct_task_spans = verified_task_spans(task, utterances)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="근거 발언을 사용할 수 없습니다."
        ) from exc
    return {
        "broadcast_id": broadcast_id,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "items": utterances,
        "official_items": excerpt_sources or (official_utterances if is_structured and view == "official" else []),
        "direct_task_spans": direct_task_spans,
        "count": len(utterances),
        "authority_status": (
            str(document.get("authority_status"))
            if official_presentations
            else "PROVISIONAL"
        ),
        "source": (
            "LIVE_STRUCTURE_SNAPSHOT" if is_structured else "OFFICIAL_TRANSCRIPT_PRESENTATION"
            if official_presentations
            else "LIVE_CAPTION_TURN"
            if live_utterances
            else "OFFICIAL_TRANSCRIPT_UTTERANCE"
        ),
        "official_reference_count": len(official_utterances) if is_structured and view == "official" else len(official_presentations),
        "publication_stage": (
            document.get("publication_stage") if official_presentations or (is_structured and view == "official" and official_utterances) else None
        ),
        "live_baseline_count": len(live_utterances),
    }


@app.get("/api/live/tasks", tags=["live"])
def live_follow_up_tasks(
    committee: str | None = None,
    ministry: str | None = None,
    limit: int = 20,
) -> dict[str, object]:
    committee = _validate_live_committee(committee)
    if ministry is not None:
        ministry = ministry.strip()
        if not ministry or len(ministry) > 50:
            raise HTTPException(status_code=422, detail="invalid ministry filter")
    if not 1 <= limit <= 100:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 100")
    try:
        with connect(get_settings().database_url) as connection:
            items = LiveRepository(connection).list_open_follow_up_tasks(
                committee,
                ministry=ministry,
                limit=limit,
            )
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="후속 과제 기록을 사용할 수 없습니다."
        ) from exc
    ministries = sorted(
        {value for item in items for value in item.get("ministries", [])}
    )
    return {
        "items": items,
        "count": len(items),
        "ministries": ministries,
        "authority_status": "PROVISIONAL",
        "source": "FINAL_CAPTION_REVISION_WITH_EXPLICIT_OPEN_TASK",
    }


@app.get("/api/live/transcript/delta", tags=["live"])
def live_transcript_delta(
    after: int = 0,
    committee: str | None = None,
    broadcast_id: UUID | None = None,
    limit: int = 200,
) -> dict[str, object]:
    if after < 0:
        raise HTTPException(status_code=422, detail="after must be zero or greater")
    if not 1 <= limit <= 500:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 500")
    committee = _validate_live_committee(committee)
    settings = get_settings()
    try:
        with connect(settings.database_url) as connection:
            items = LiveRepository(connection).transcript_events_after(
                after,
                committee_name=committee,
                broadcast_id=broadcast_id,
                limit=limit,
            )
            broadcast_ids = sorted({item["broadcast_id"] for item in items})
            source_event_count = len(items)
            next_cursor = items[-1]["cursor"] if items else after
            overrides = SpeakerRepository(connection).override_map(broadcast_ids)
            items = apply_speaker_overrides(items, overrides)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="LIVE 자막 데이터베이스를 사용할 수 없습니다."
        ) from exc
    return {
        "items": items,
        "count": len(items),
        "after": after,
        "next_cursor": next_cursor,
        "has_more": source_event_count == limit,
        "authority_status": "LIVE",
    }


@app.get("/api/data-sources", tags=["system"])
def data_sources() -> dict[str, object]:
    sources = public_catalog()
    return {
        "items": sources,
        "summary": {
            "total": len(sources),
            "application_required": sum(
                item["status"] == "APPLICATION_REQUIRED" for item in sources
            ),
            "callable": sum(bool(item["callable"]) for item in sources),
        },
    }


@app.post("/api/watch/session", tags=["watch"])
def create_watch_session(
    request: Request,
    response: Response,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    if not get_settings().watch_alerts_enabled:
        raise HTTPException(
            status_code=503, detail="관심주제 알림 기능이 비활성화되어 있습니다."
        )
    try:
        with connect(get_settings().database_url) as connection:
            repository = WatchRepository(connection)
            existing = repository.subscriber_for_token(x_watch_token)
            if existing is not None:
                return {
                    "subscriber_id": existing,
                    "token": "",
                    "token_type": "Secure-Cookie",
                    "session_mode": "COOKIE",
                }
            subscriber_id, token = WatchRepository(connection).create_subscriber()
            web_token = WatchDeliveryRepository(connection).create_web_session(
                subscriber_id, user_agent=request.headers.get("user-agent", ""),
            )
            set_watch_cookie(response, web_token)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="관심주제 세션을 시작할 수 없습니다."
        ) from exc
    return {
        "subscriber_id": subscriber_id,
        "token": token,
        "token_type": "X-Watch-Token",
        "session_mode": "COOKIE_WITH_LEGACY_FALLBACK",
    }


@app.post("/api/watch/session/upgrade", tags=["watch"])
def upgrade_watch_session(
    request: Request,
    response: Response,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            token = WatchDeliveryRepository(connection).create_web_session(
                subscriber_id, user_agent=request.headers.get("user-agent", ""),
            )
            set_watch_cookie(response, token)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="보안 세션으로 전환할 수 없습니다."
        ) from exc
    return {"upgraded": True, "session_mode": "COOKIE"}


@app.delete("/api/watch/session/current", tags=["watch"])
def revoke_current_watch_session(
    request: Request,
    response: Response,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    settings = get_settings()
    token = request.cookies.get(settings.watch_session_cookie_name)
    try:
        with connect(settings.database_url) as connection:
            _watch_subscriber(connection, x_watch_token)
            revoked = bool(token) and WatchDeliveryRepository(
                connection
            ).revoke_web_session(token)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="현재 기기 세션을 종료할 수 없습니다."
        ) from exc
    clear_watch_cookie(response)
    return {"revoked": bool(revoked)}


@app.delete("/api/watch/session/all", tags=["watch"])
def revoke_all_watch_sessions(
    response: Response,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            revoked = WatchDeliveryRepository(connection).revoke_all_web_sessions(
                subscriber_id
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="전체 기기 세션을 종료할 수 없습니다."
        ) from exc
    clear_watch_cookie(response)
    return {"revoked": revoked}


@app.get("/api/watch/rules", tags=["watch"])
def watch_rules(x_watch_token: str | None = Header(default=None)) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            items = WatchRepository(connection).list_rules(subscriber_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="관심주제 설정을 불러올 수 없습니다."
        ) from exc
    return {"items": items, "count": len(items)}


@app.post("/api/watch/rules", tags=["watch"])
def create_watch_rule(
    payload: WatchRulePayload,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    if payload.institution and payload.institution not in ALLOWED_INSTITUTIONS:
        raise HTTPException(status_code=422, detail="지원하지 않는 기관 범위입니다.")
    includes = _clean_watch_terms(payload.include_terms)
    excludes = (
        _clean_watch_terms(payload.exclude_terms) if payload.exclude_terms else []
    )
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            item = WatchRepository(connection).create_rule(
                subscriber_id,
                name=" ".join(payload.name.split()),
                include_terms=includes,
                exclude_terms=excludes,
                institution=payload.institution,
                committee_name=(payload.committee_name or "").strip() or None,
                kakao_enabled=payload.kakao_enabled,
            )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="관심주제를 저장할 수 없습니다."
        ) from exc
    return item


@app.put("/api/watch/rules/{rule_id}", tags=["watch"])
def update_watch_rule(
    rule_id: UUID,
    payload: WatchRuleUpdatePayload,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    values = payload.model_dump(exclude_unset=True)
    if values.get("institution") and values["institution"] not in ALLOWED_INSTITUTIONS:
        raise HTTPException(status_code=422, detail="지원하지 않는 기관 범위입니다.")
    if "include_terms" in values:
        values["include_terms"] = _clean_watch_terms(values["include_terms"])
    if "exclude_terms" in values:
        values["exclude_terms"] = (
            _clean_watch_terms(values["exclude_terms"])
            if values["exclude_terms"]
            else []
        )
    if "name" in values:
        values["name"] = " ".join(values["name"].split())
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            item = WatchRepository(connection).update_rule(
                subscriber_id, rule_id, **values
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="관심주제를 수정할 수 없습니다."
        ) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="관심주제를 찾을 수 없습니다.")
    return item


@app.delete("/api/watch/rules/{rule_id}", tags=["watch"])
def delete_watch_rule(
    rule_id: UUID,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            deleted = WatchRepository(connection).delete_rule(subscriber_id, rule_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="관심주제를 삭제할 수 없습니다."
        ) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="삭제할 알림 주제를 찾을 수 없습니다.")
    return {"deleted": deleted}


@app.get("/api/watch/rules/{rule_id}/report", tags=["watch"])
def watch_rule_report(
    rule_id: UUID,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    try:
        settings = get_settings()
        with connect(settings.database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            repository = WatchRepository(connection)
            item = repository.latest_rule_report(subscriber_id, rule_id)
            if item is not None and settings.watch_llm_enabled:
                current_ids = {str(match["match_id"]) for match in item.get("matches") or []}
                integrated = item.get("integrated_summary") or {}
                saved_ids = {
                    str(match_id)
                    for match_id in integrated.get("evidence_match_ids", [])
                }
                if integrated.get("prompt_version") not in WATCH_REPORT_COMPATIBLE_PROMPT_VERSIONS:
                    saved_ids = set()
                new_evidence_count = len(current_ids - saved_ids)
                if new_evidence_count >= settings.watch_llm_min_new_matches:
                    item["summary_requested"] = repository.request_rule_report_summary(
                        subscriber_id, item["session_id"],
                    )
                    item["summary_status"] = (
                        "UPDATING" if item.get("integrated_summary") else "GENERATING"
                    )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="알림 주제 보고서를 불러올 수 없습니다."
        ) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="알림 주제를 찾을 수 없습니다.")
    return item


@app.get("/api/watch/notifications", tags=["watch"])
def watch_notifications(
    limit: int = 50,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    if not 1 <= limit <= 100:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 100")
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            return WatchRepository(connection).list_notifications(
                subscriber_id, limit=limit
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="알림 내역을 불러올 수 없습니다."
        ) from exc


@app.post("/api/watch/notifications/{notification_id}/read", tags=["watch"])
def read_watch_notification(
    notification_id: UUID,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            updated = WatchRepository(connection).mark_notification_read(
                subscriber_id,
                notification_id,
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="알림 상태를 저장할 수 없습니다."
        ) from exc
    return {"updated": updated}


@app.delete("/api/watch/notifications/{notification_id}", tags=["watch"])
def delete_watch_notification(
    notification_id: UUID,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            deleted = WatchRepository(connection).delete_notification(
                subscriber_id,
                notification_id,
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="감지 기록을 삭제할 수 없습니다."
        ) from exc
    return {"deleted": deleted}


@app.delete("/api/watch/notifications", tags=["watch"])
def clear_read_watch_notifications(
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            deleted_count = WatchRepository(connection).clear_read_notifications(
                subscriber_id
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="읽은 감지 기록을 정리할 수 없습니다."
        ) from exc
    return {"deleted_count": deleted_count}


@app.get("/api/watch/metrics", tags=["watch"])
def watch_metrics(
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            metrics = WatchRepository(connection).metrics(subscriber_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="알림 운영 지표를 불러올 수 없습니다."
        ) from exc
    return {
        **metrics,
        "retention_limit": 50,
        "authority_status": "OPERATIONAL_METRIC",
    }


@app.get("/api/watch/kakao/status", tags=["watch"])
def watch_kakao_status(
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    settings = get_settings()
    provider = KakaoNotificationProvider(settings)
    try:
        with connect(settings.database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            account = WatchDeliveryRepository(connection).status(subscriber_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="Kakao 연결 상태를 불러올 수 없습니다."
        ) from exc
    return {**provider.configuration(), **account, "provider": "KAKAO"}


@app.post("/api/watch/kakao/authorize", tags=["watch"])
def watch_kakao_authorize(
    request: Request,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    settings = get_settings()
    provider = KakaoNotificationProvider(settings)
    if not provider.configured():
        raise HTTPException(
            status_code=503, detail="Kakao 연결 설정이 완료되지 않았습니다."
        )
    try:
        with connect(settings.database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            state = WatchDeliveryRepository(connection).begin_oauth(subscriber_id)
            _, redirect_uri = public_watch_context(
                settings, request.headers.get("x-forwarded-host", ""),
            )
            url = provider.authorization_url(state, redirect_uri=redirect_uri)
    except HTTPException:
        raise
    except KakaoProviderError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="Kakao 연결을 시작할 수 없습니다."
        ) from exc
    return {"authorization_url": url, "expires_in_seconds": 600}


@app.get("/api/watch/kakao/callback", tags=["watch"], include_in_schema=False)
def watch_kakao_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    settings = get_settings()
    destination, redirect_uri = public_watch_context(
        settings, request.headers.get("x-forwarded-host", ""),
    )
    destination = destination or "/"
    if error or not code or not state:
        return RedirectResponse(f"{destination}?watch_kakao=denied", status_code=303)
    try:
        with connect(settings.database_url) as connection:
            repository = WatchDeliveryRepository(connection)
            subscriber_id = repository.consume_oauth(state)
            if subscriber_id is None:
                raise KakaoProviderError(
                    "만료되거나 사용된 Kakao 연결 요청입니다.", 400
                )
            account = KakaoNotificationProvider(settings).exchange_code(
                code, redirect_uri=redirect_uri,
            )
            if "talk_message" not in account["scopes"]:
                raise KakaoProviderError("Kakao 메시지 전송 동의가 필요합니다.", 400)
            repository.lock_kakao_identity(account["kakao_user_id"])
            canonical_id = (
                repository.subscriber_for_kakao_user(account["kakao_user_id"])
                or subscriber_id
            )
            # When a Kakao identity already has a canonical account, its cloud
            # rules remain authoritative. Login must not silently import rules
            # from a transient browser subscriber and accumulate duplicates.
            repository.save_account(canonical_id, account)
            web_token = repository.create_web_session(
                canonical_id, user_agent=request.headers.get("user-agent", ""),
            )
    except KakaoProviderError as exc:
        result = "consent_required" if "동의" in str(exc) else "failed"
        return RedirectResponse(f"{destination}?watch_kakao={result}", status_code=303)
    except Exception:
        return RedirectResponse(f"{destination}?watch_kakao=failed", status_code=303)
    response = RedirectResponse(f"{destination}?watch_kakao=connected", status_code=303)
    set_watch_cookie(response, web_token)
    return response


@app.delete("/api/watch/kakao", tags=["watch"])
def watch_kakao_disconnect(
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    settings = get_settings()
    try:
        with connect(settings.database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            repository = WatchDeliveryRepository(connection)
            # Remote unlink revokes every token for the same Kakao user/app,
            # including tokens owned by another service. Disconnect only this
            # PoC's account and outbox; app-level revocation is an operator task.
            repository.disconnect(subscriber_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="Kakao 연결을 해제할 수 없습니다."
        ) from exc
    return {"disconnected": True, "remote_unlinked": False, "warning": ""}


@app.get("/api/watch/admin/reviews", tags=["watch-admin"])
def watch_admin_reviews(
    limit: int = 50,
    x_watch_admin_token: str | None = Header(default=None),
) -> dict[str, object]:
    _watch_admin(x_watch_admin_token)
    if not 1 <= limit <= 100:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 100")
    try:
        with connect(get_settings().database_url) as connection:
            items = WatchOperationsRepository(connection).review_queue(limit=limit)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="운영 검토 목록을 불러올 수 없습니다."
        ) from exc
    return {"items": items, "count": len(items), "automatic_judgment_preserved": True}


@app.get("/api/watch/admin/session", tags=["watch-admin"])
def watch_admin_session(
    x_watch_admin_token: str | None = Header(default=None),
) -> dict[str, bool]:
    """Validate the tab-scoped operator session without loading operational data."""
    _watch_admin(x_watch_admin_token)
    return {"authenticated": True}


@app.post("/api/watch/admin/reviews/{verification_id}", tags=["watch-admin"])
def decide_watch_admin_review(
    verification_id: UUID,
    payload: WatchReviewDecisionPayload,
    x_watch_admin_token: str | None = Header(default=None),
) -> dict[str, object]:
    _watch_admin(x_watch_admin_token)
    if payload.decision not in {"APPROVE", "CORRECT", "DEFER"}:
        raise HTTPException(status_code=422, detail="지원하지 않는 검토 결정입니다.")
    try:
        with connect(get_settings().database_url) as connection:
            item = WatchOperationsRepository(connection).decide(
                verification_id,
                decision=payload.decision,
                note=" ".join(payload.note.split()),
                reviewed_by=" ".join(payload.reviewed_by.split()),
            )
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="운영 검토 결정을 저장할 수 없습니다."
        ) from exc
    if item is None:
        raise HTTPException(
            status_code=404, detail="자동 판정 항목을 찾을 수 없습니다."
        )
    return item


@app.post("/api/watch/admin/live-regression/run", tags=["watch-admin"])
def run_watch_live_regression(
    limit: int = 20,
    x_watch_admin_token: str | None = Header(default=None),
) -> dict[str, object]:
    _watch_admin(x_watch_admin_token)
    if not 1 <= limit <= 100:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 100")
    try:
        with connect(get_settings().database_url) as connection:
            items = WatchOperationsRepository(connection).audit_recent(limit=limit)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="실방송 회귀 점검을 실행할 수 없습니다."
        ) from exc
    return {"items": items, "count": len(items)}


@app.get("/api/watch/admin/live-regression", tags=["watch-admin"])
def watch_live_regression_status(
    limit: int = 50,
    x_watch_admin_token: str | None = Header(default=None),
) -> dict[str, object]:
    _watch_admin(x_watch_admin_token)
    try:
        with connect(get_settings().database_url) as connection:
            items = WatchOperationsRepository(connection).latest_audits(limit=limit)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="실방송 회귀 이력을 불러올 수 없습니다."
        ) from exc
    return {"items": items, "count": len(items)}


@app.get("/api/watch/sessions/{session_id}", tags=["watch"])
def watch_session_detail(
    session_id: UUID,
    x_watch_token: str | None = Header(default=None),
) -> dict[str, object]:
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            item = WatchRepository(connection).session(subscriber_id, session_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="관련 발언 흐름을 불러올 수 없습니다."
        ) from exc
    if item is None:
        raise HTTPException(
            status_code=404, detail="관련 발언 흐름을 찾을 수 없습니다."
        )
    return item


@app.post("/api/watch/test-broadcasts", tags=["watch"])
def start_watch_test_broadcast(
    payload: WatchTestBroadcastPayload | None = None,
    x_watch_token: str | None = Header(default=None),
    x_watch_admin_token: str | None = Header(default=None),
) -> dict[str, object]:
    _watch_admin(x_watch_admin_token)
    payload = payload or WatchTestBroadcastPayload()
    if not get_settings().watch_test_broadcasts_enabled:
        raise HTTPException(
            status_code=503, detail="테스트 방송 기능이 비활성화되어 있습니다."
        )
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            rules = [
                item
                for item in WatchRepository(connection).list_rules(subscriber_id)
                if item["enabled"]
            ]
            if not rules:
                raise HTTPException(
                    status_code=409, detail="먼저 관심주제를 하나 이상 등록해 주세요."
                )
            if payload.replay_mode not in {"SYNTHETIC", REPLAY_MODE}:
                raise HTTPException(status_code=422, detail="지원하지 않는 테스트 방송입니다.")
            replay_text = " ".join(
                str(step["text"]) for step in build_hasi_ai_replay_script()
            ).casefold()
            matching_rules = [
                rule for rule in rules
                if rule.get("institution") in {None, "", "LEGISLATURE"}
                and any(
                    str(term).strip().casefold() in replay_text
                    for term in rule.get("include_terms") or []
                    if str(term).strip()
                )
            ] if payload.replay_mode == REPLAY_MODE else rules
            if not matching_rules:
                raise HTTPException(
                    status_code=409,
                    detail="이 행안위 구간에서 감지할 AI·인공지능·행정안전부 알람을 먼저 등록해 주세요.",
                )
            if payload.kakao_delivery_enabled:
                if not WatchDeliveryRepository(connection).connected(subscriber_id):
                    raise HTTPException(
                        status_code=409,
                        detail="카카오 나에게 보내기를 먼저 연결해 주세요.",
                    )
                if not any(rule.get("kakao_enabled") for rule in matching_rules):
                    raise HTTPException(
                        status_code=409,
                        detail="감지 가능한 알람 주제에서 ‘카카오로도 받기’를 켜 주세요.",
                    )
            keyword = str(matching_rules[0]["include_terms"][0])
            item = WatchTestRepository(connection).start(
                subscriber_id,
                keyword,
                datetime.now(ZoneInfo("UTC")),
                replay_mode=payload.replay_mode,
                kakao_delivery_enabled=payload.kakao_delivery_enabled,
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="행안위 재현 테스트 방송을 시작할 수 없습니다."
        ) from exc
    return {
        **item,
        "keyword": keyword,
        "actual_timing": False,
        "timing_mode": "ACCELERATED" if payload.replay_mode == REPLAY_MODE else "SYNTHETIC",
        "estimated_duration_seconds": (
            REPLAY_ESTIMATED_DURATION_SECONDS
            if payload.replay_mode == REPLAY_MODE else 36
        ),
    }


@app.post("/api/watch/test-broadcasts/{test_id}/playback-ready", tags=["watch"])
def activate_watch_test_broadcast(
    test_id: UUID,
    x_watch_token: str | None = Header(default=None),
    x_watch_admin_token: str | None = Header(default=None),
) -> dict[str, object]:
    _watch_admin(x_watch_admin_token)
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            item = WatchTestRepository(connection).activate(
                subscriber_id, test_id, datetime.now(ZoneInfo("UTC")),
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="영상과 자막 재현을 동기화할 수 없습니다."
        ) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="테스트 방송을 찾을 수 없습니다.")
    return item


@app.get("/api/watch/test-broadcasts/latest", tags=["watch"])
def latest_watch_test_broadcast(
    x_watch_token: str | None = Header(default=None),
    x_watch_admin_token: str | None = Header(default=None),
) -> dict[str, object]:
    _watch_admin(x_watch_admin_token)
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            item = WatchTestRepository(connection).latest(subscriber_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="테스트 방송 상태를 불러올 수 없습니다."
        ) from exc
    return {"item": item}


@app.get("/api/watch/test-broadcasts/{test_id}", tags=["watch"])
def watch_test_broadcast(
    test_id: UUID,
    x_watch_token: str | None = Header(default=None),
    x_watch_admin_token: str | None = Header(default=None),
) -> dict[str, object]:
    _watch_admin(x_watch_admin_token)
    try:
        with connect(get_settings().database_url) as connection:
            subscriber_id = _watch_subscriber(connection, x_watch_token)
            item = WatchTestRepository(connection).get(subscriber_id, test_id)
            if item is None:
                raise HTTPException(
                    status_code=404, detail="테스트 방송을 찾을 수 없습니다."
                )
            snapshot = LiveRepository(connection).test_transcript_snapshot(
                item["broadcast_id"],
                lifecycle_status=item["lifecycle_status"],
            )
            snapshot = _present_transcript(
                connection, snapshot, official_speakers=False
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="테스트 방송 기록을 불러올 수 없습니다."
        ) from exc
    return {**item, "transcript": snapshot}


WEB_DIR = PROJECT_DIR / "web"
if WEB_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(Path(WEB_DIR) / "index.html")


@app.get("/api/watch/dispatches/{dispatch_id}", tags=["watch"])
def watch_dispatch_detail(dispatch_id: UUID, x_watch_token: str | None = Header(default=None)) -> dict[str, object]:
    from .db.watch_lifecycle_repository import WatchLifecycleRepository
    with connect(get_settings().database_url) as connection:
        subscriber_id = _watch_subscriber(connection, x_watch_token)
        item = WatchLifecycleRepository(connection).detail(subscriber_id, dispatch_id)
    if item is None:
        raise HTTPException(status_code=404, detail="발송 요약을 찾을 수 없습니다.")
    return item
