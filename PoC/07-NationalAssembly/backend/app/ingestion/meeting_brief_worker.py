from __future__ import annotations

from ..db.caption_policy import audio_allowed, transcript_source

import argparse
import json
import time
from copy import deepcopy
from typing import Any
from uuid import UUID

import requests

from ..config import get_settings
from ..db.connection import connect
from ..db.live_repository import LiveRepository
from ..db.openai_daily_budget import DailyTokenLimitReached, OpenAIDailyBudget
from ..db.meeting_brief_repository import MeetingBriefRepository
from ..db.migrate import apply_migrations
from ..db.speaker_repository import SpeakerRepository
from ..db.summary_repository import SummaryRepository
from ..domain.assembly_expansion import meeting_ids
from ..domain.scope import (
    NATIONAL_ASSEMBLY_BODIES,
    TARGET_COMMITTEES,
    is_live_transcript_scope,
)
from ..services.broadcast_review_v2 import build_broadcast_review
from ..services.fallback_meeting_brief import (
    MODEL as FALLBACK_MODEL,
)
from ..services.fallback_meeting_brief import (
    PROMPT_VERSION as FALLBACK_PROMPT_VERSION,
)
from ..services.fallback_meeting_brief import (
    PROVIDER as FALLBACK_PROVIDER,
)
from ..services.fallback_meeting_brief import (
    build_fallback_meeting_brief,
)
from ..services.live_topic_lineage import (
    attach_live_topic_lineage,
    build_live_topic_clusters,
)
from ..services.live_topic_mapping import (
    MAPPING_VERSION,
    apply_semantic_mapping,
    mark_semantic_mapping_failed,
    revalidate_stored_semantic_mapping,
    semantic_mapping_input_hash,
    unresolved_live_topic_clusters,
)
from ..services.model_workloads import reserve_openai_workload
from ..services.meeting_brief import (
    ANALYSIS_CACHE_VERSION,
    OPENROUTER_FINAL_RETRY_MODEL,
    PROMPT_VERSION,
    MalformedMeetingBriefResponse,
    MistralMeetingBriefClient,
    NvidiaMeetingBriefClient,
    OpenAIMeetingBriefClient,
    OpenRouterMeetingBriefClient,
    assign_live_topic_clusters,
    improve_promoted_topic_summaries,
    meeting_transcript_hash,
)
from ..services.meeting_topic_groups import attach_meeting_topic_groups
from ..services.meeting_sessions import (
    SESSION_VERSION,
    attach_meeting_sessions,
    build_meeting_sessions,
)
from ..services.mistral_budget import (
    mistral_budget_reached,
    mistral_budget_values,
)
from ..services.summary_cache import MonthlyTokenLimitReached
from ..services.summary_client import summary_identity
from ..services.transcript_presentation import (
    apply_speaker_overrides,
    executive_meeting_content_segments,
    group_transcript_segments,
)


def prepare_brief_utterances(
    connection: Any,
    broadcast_id: Any,
    segments: list[dict[str, Any]],
    *,
    provider: str,
    model: str,
    summary_prompt_version: str,
    include_segment_ends: bool = False,
) -> list[dict[str, Any]]:
    overrides = SpeakerRepository(connection).override_map([broadcast_id])
    presented = apply_speaker_overrides(
        [{**item, "broadcast_id": broadcast_id} for item in segments],
        overrides,
    )
    utterances = group_transcript_segments(presented, include_segment_ends=include_segment_ends)
    cached = SummaryRepository(connection).summary_map(
        [broadcast_id],
        provider=provider,
        model=model,
        prompt_version=summary_prompt_version,
        utterances=utterances,
    )
    for utterance in utterances:
        item = cached.get((broadcast_id, utterance["content_hash"]))
        if item:
            utterance["summary"] = item["summary"]
            utterance["summary_kind"] = "AI_CACHED"
            utterance["live_insight"] = item.get("live_insight") or None
    from ..db.live_discussion_repository import LiveDiscussionRepository
    LiveDiscussionRepository(connection).attach(utterances)
    return utterances


_nvidia_retry_after = 0.0


def openrouter_brief_has_capacity(settings: Any) -> bool | None:
    """Check the shared gateway budget; unknown means try the gateway."""
    if not settings.openrouter_gateway_status_url:
        return None
    try:
        response = requests.get(settings.openrouter_gateway_status_url, timeout=2.0)
        response.raise_for_status()
        gateway = response.json()
        if not isinstance(gateway, dict):
            return None
        reserved = int(gateway.get("reserved") or 0)
        limit = int(gateway.get("operational_limit") or settings.openrouter_daily_limit)
        return reserved < limit
    except (requests.RequestException, ValueError, TypeError):
        return None


def automatic_brief_provider(settings: Any) -> str:
    """Select the enabled workload policy."""
    if getattr(settings, "model_workload_groups_enabled", False):
        return "openai"
    if (
        settings.meeting_brief_nvidia_enabled
        and settings.nvidia_api_key
        and time.monotonic() >= _nvidia_retry_after
    ):
        return "nvidia"
    if openrouter_brief_has_capacity(settings) is not False:
        return "openrouter"
    from ..services.auxiliary_models import enabled_auxiliaries
    extras = enabled_auxiliaries(settings)
    return extras[0] if extras else ("openai" if settings.openai_api_key else "openrouter")


class ProviderPolicyDeferred(RuntimeError):
    """The paid fallback is unavailable until the shared free quota is exhausted."""


def require_openai_fallback(settings: Any) -> None:
    if getattr(settings, "model_workload_groups_enabled", False):
        return
    # Check again at reservation time: UTC rollover can replenish the free pool
    # after a client was constructed. An unknown status never authorizes spend.
    if openrouter_brief_has_capacity(settings) is not False:
        raise ProviderPolicyDeferred('OPENROUTER_QUOTA_NOT_EXHAUSTED')


def narrative_backfill_ready(output: list[dict], structure_items: list[dict],
                             review_items: list[dict]) -> bool:
    return not structure_items and not review_items and all(
        item.get('status') == 'CACHED' for item in output)


def meeting_brief_identity(
    settings: Any, *, provider_override: str | None = None,
) -> tuple[str, str, str]:
    provider, model, _ = summary_identity(settings)
    provider = str(
        provider_override or getattr(settings, "meeting_brief_provider", "") or provider
    ).strip().lower()
    if provider == "auto":
        provider = automatic_brief_provider(settings)
    if provider == "nvidia":
        model = str(settings.meeting_brief_nvidia_model or "nvidia/nemotron-3-ultra-550b-a55b")
    elif provider == "openrouter":
        model = str(settings.meeting_brief_model or OPENROUTER_FINAL_RETRY_MODEL)
    elif provider == "mistral":
        model = str(
            getattr(settings, "meeting_brief_mistral_model", "")
            or "mistral-small-2603"
        )
    elif provider in {"groq", "gemini"}:
        model = getattr(settings, provider + "_aux_model")
    elif provider == "openai":
        model = str(settings.openai_integration_model if getattr(settings, "model_workload_groups_enabled", False)
                    else settings.meeting_brief_openai_model or "gpt-5.4-mini")
    return provider, model, PROMPT_VERSION


def safe_brief_error_code(exc: Exception) -> str:
    """Return an operational error code without leaking an upstream response body."""
    from ..db.auxiliary_model_budget import AuxiliaryUnavailable
    if isinstance(exc, AuxiliaryUnavailable) and str(exc) in {'AUXILIARY_RATE_WAIT','AUXILIARY_DAILY_LIMIT','AUXILIARY_INPUT_TOO_LARGE','AUXILIARY_DISABLED'}:
        return str(exc)
    status = None
    if isinstance(exc, requests.HTTPError):
        status = getattr(exc.response, "status_code", None)
    if isinstance(exc, MalformedMeetingBriefResponse):
        finish_reason = str(exc.usage_metadata.get("finish_reason") or "").lower()
        if finish_reason in {"content_filter", "length"}:
            return f"MalformedMeetingBriefResponse:{finish_reason.upper()}"
    return f"{type(exc).__name__}:HTTP_{status}" if status else type(exc).__name__


def brief_retry_hours(exc: Exception) -> float:
    from ..db.auxiliary_model_budget import AuxiliaryUnavailable
    if isinstance(exc, MalformedMeetingBriefResponse) and str(exc.usage_metadata.get('finish_reason','')).lower() == 'length':
        return 5 / 60
    if isinstance(exc, AuxiliaryUnavailable):
        return 5 / 60
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return 5 / 60
    status = (
        getattr(exc.response, "status_code", None)
        if isinstance(exc, requests.HTTPError)
        else None
    )
    return 1 if status in {409, 429} or (isinstance(status, int) and status >= 500) else 6


def map_unlinked_brief_once(
    brief: dict[str, Any], client: OpenRouterMeetingBriefClient, *, force: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    assignment = brief.get("live_topic_assignment") or {}
    if (assignment.get("semantic_mapping_version") == MAPPING_VERSION
            and assignment.get("semantic_mapping_status") in {"COMPLETED", "COMPLETED_REVALIDATED"}
            and not force):
        return attach_meeting_topic_groups(brief), {"status": "CACHED", "api_requests": 0}
    clusters = unresolved_live_topic_clusters(brief)
    if not clusters:
        return attach_meeting_topic_groups(brief), {"status": "NO_UNLINKED", "api_requests": 0}
    input_hash = semantic_mapping_input_hash(list(brief.get("topics") or []), clusters)
    try:
        mapping, metadata = client.map_live_topics(brief, clusters)
        if getattr(client, "provider", "") == "nvidia":
            with connect(get_settings().database_url) as usage_connection:
                SummaryRepository(usage_connection).record_monthly_token_usage(
                    "nvidia", client.model, metadata,
                )
    except DailyTokenLimitReached:
        return attach_meeting_topic_groups(brief), {
            "status": "DEFERRED", "api_requests": 0,
        }
    except Exception as exc:
        failed = mark_semantic_mapping_failed(
            brief,
            input_hash=input_hash,
            model=client.model,
            error=safe_brief_error_code(exc),
        )
        return attach_meeting_topic_groups(failed), {
            "status": "FAILED",
            "api_requests": 1,
            "error": safe_brief_error_code(exc),
        }
    mapped = apply_semantic_mapping(
        brief,
        mapping,
        input_hash=input_hash,
        model=str(metadata.get("model") or client.model),
        request_id=str(metadata.get("request_id") or ""),
    )
    return attach_meeting_topic_groups(mapped), {
        "status": "COMPLETED",
        "api_requests": 1,
        "assigned": len(mapping.get("assignments") or []),
        "unresolved": len(mapping.get("unresolved_cluster_ids") or []),
    }


def generate_one(
    broadcast_id: UUID,
    *,
    force: bool = False,
    provider_override: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    summary_provider, summary_model, _ = meeting_brief_identity(
        settings, provider_override=provider_override,
    )
    if not settings.ai_enrichment_enabled or summary_provider not in {"mistral", "nvidia", "openrouter", "openai", "groq", "gemini"}:
        raise RuntimeError("AI meeting brief enrichment is not enabled")
    live_summary_provider, live_summary_model, summary_prompt_version = summary_identity(
        settings,
    )
    with connect(settings.database_url) as connection:
        row = connection.execute(
            """
            SELECT id, title, committee_name, detected_at, ended_at, institution, external_id
            FROM live_broadcasts
            WHERE id = %s
              AND (
                    (institution = 'LEGISLATURE' AND source_system = 'assembly.webcast.go.kr')
                    OR (institution = 'EXECUTIVE' AND source_system = 'ktv.go.kr')
                  )
              AND lifecycle_status = 'ENDED'
            """,
            (broadcast_id,),
        ).fetchone()
        if not row:
            raise ValueError("eligible ended broadcast not found")
        meeting = dict(
            zip(
                (
                    "broadcast_id",
                    "title",
                    "committee_name",
                    "detected_at",
                    "ended_at",
                    "institution",
                    "external_id",
                ),
                row,
                strict=True,
            )
        )
        if (
            meeting["institution"] == "LEGISLATURE"
            and not is_live_transcript_scope(meeting["committee_name"])
            and meeting["external_id"] not in meeting_ids()
        ):
            raise ValueError("broadcast is outside the configured assembly scope")
        snapshot = LiveRepository(connection).ended_transcript_snapshot(broadcast_id)
        analysis_segments = snapshot["segments"]
        if meeting["institution"] == "EXECUTIVE":
            analysis_segments = executive_meeting_content_segments(analysis_segments)
        utterances = prepare_brief_utterances(
            connection,
            broadcast_id,
            analysis_segments,
            provider=live_summary_provider,
            model=live_summary_model,
            summary_prompt_version=summary_prompt_version,
        )
        lifecycle = {broadcast_id: "ENDED"}
        build_meeting_sessions(
            utterances,
            lifecycle_by_broadcast=lifecycle,
        )
        live_topic_clusters, _, _ = build_live_topic_clusters(utterances)
        evidence_summaries = {
            str(item["utterance_id"]): str(item.get("summary") or "")
            for item in utterances
            if item.get("summary")
        }

        def enrich_brief(brief: dict[str, Any]) -> dict[str, Any]:
            source = improve_promoted_topic_summaries(
                deepcopy(brief), evidence_summaries,
            )
            existing_lineage = source.get("live_topic_lineage") or {}
            existing_clusters = [
                item
                for item in existing_lineage.get("clusters") or []
                if isinstance(item, dict) and item.get("id")
            ]
            assignment_clusters = existing_clusters or live_topic_clusters
            if assignment_clusters and not source.get("live_topic_assignment"):
                for topic in source.get("topics") or []:
                    topic.pop("live_topic_cluster_ids", None)
                    topic.pop("live_topic_fallback_cluster_ids", None)
                assignment = assign_live_topic_clusters(
                    source.get("topics") or [],
                    assignment_clusters,
                )
                assignment["method"] = "DETERMINISTIC_BACKFILL"
                assignment["additional_llm_calls"] = 0
                source["live_topic_assignment"] = assignment
            elif not source.get("live_topic_assignment"):
                source["live_topic_assignment"] = {
                    "source_count": 0,
                    "model_assigned_count": 0,
                    "fallback_assigned_count": 0,
                    "unassigned_count": 0,
                    "fallback_cluster_ids": [],
                    "method": "NO_SAVED_LIVE_TOPICS",
                    "additional_llm_calls": 0,
                }
            if existing_clusters:
                trusted_ids = {
                    str(cluster.get("id"))
                    for cluster in existing_clusters
                    if cluster.get("mapping_status")
                    in {
                        "SYNTHESIS_ASSIGNED",
                        "DETERMINISTIC_FALLBACK",
                        "DIRECT_EVIDENCE",
                        "SEMANTIC_ASSIGNED",
                    }
                }
                for topic in source.get("topics") or []:
                    topic["live_topic_cluster_ids"] = [
                        str(cluster_id)
                        for cluster_id in topic.get("live_topic_cluster_ids") or []
                        if str(cluster_id) in trusted_ids
                    ]
                source.pop("live_topic_lineage", None)
                source = attach_live_topic_lineage(source, utterances)
            else:
                source = attach_live_topic_lineage(source, utterances)
            return attach_meeting_topic_groups(
                attach_meeting_sessions(
                    source,
                    utterances,
                    lifecycle_by_broadcast=lifecycle,
                )
            )

        transcript_hash = meeting_transcript_hash(utterances)
        repository = MeetingBriefRepository(connection)
        cached = repository.get_cached(
            broadcast_id,
            transcript_hash,
            provider=summary_provider,
            model=summary_model,
            prompt_version=PROMPT_VERSION,
        )
        if not cached and not force:
            prior = repository.latest(broadcast_id)
            if (
                prior
                and prior.get("provider") == summary_provider
                and prior.get("prompt_version") == PROMPT_VERSION
                and int(prior.get("source_last_event_cursor") or 0)
                == int(snapshot.get("cursor") or 0)
            ):
                cached = prior
        if cached and not force:
            enriched = enrich_brief(cached["brief"])
            if enriched != cached["brief"]:
                cached = repository.update_brief(cached["brief_id"], enriched)
            lineage = cached["brief"].get("live_topic_lineage") or {}
            return {
                "broadcast_id": str(broadcast_id),
                "status": "CACHED",
                "transcript_hash": transcript_hash,
                "topic_count": len(cached["brief"].get("topics", [])),
                "task_count": len(cached["brief"].get("tasks", [])),
                "live_topic_clusters": int(lineage.get("cluster_count") or 0),
                "unmapped_live_topics": int(lineage.get("unmapped_cluster_count") or 0),
                "api_requests": 0,
            }
        review_topics = build_broadcast_review(
            meeting,
            [item for item in analysis_segments if item.get("is_final") is True],
        )
        fallback = build_fallback_meeting_brief(
            meeting,
            utterances,
            review_topics,
        )
        fallback = enrich_brief(fallback)
        repository.save(
            broadcast_id,
            transcript_hash,
            int(snapshot.get("cursor") or 0),
            fallback,
            provider=FALLBACK_PROVIDER,
            model=FALLBACK_MODEL,
            prompt_version=FALLBACK_PROMPT_VERSION,
            usage_metadata={
                "api_requests": 0,
                "source": "DETERMINISTIC_BROADCAST_REVIEW",
            },
        )
        if (
            repository.is_deferred(
                broadcast_id,
                transcript_hash,
                provider=summary_provider,
                model=summary_model,
                prompt_version=PROMPT_VERSION,
            )
            and not force
        ):
            return {
                "broadcast_id": str(broadcast_id),
                "status": "DEFERRED",
                "transcript_hash": transcript_hash,
                "api_requests": 0,
            }

        repository.save_progress(
            broadcast_id,
            transcript_hash,
            provider=summary_provider,
            model=summary_model,
            prompt_version=PROMPT_VERSION,
            status="PROCESSING",
            phase="ANALYZING",
            total_utterances=len(utterances),
            processed_utterances=0,
            total_chunks=0,
            completed_chunks=0,
        )

    def reserve_openai_tokens(estimated_tokens: int):
        require_openai_fallback(settings)
        with connect(settings.database_url) as quota_connection:
            return OpenAIDailyBudget(quota_connection).reserve(
                estimated_tokens, settings.openai_daily_token_limit,
            )

    def settle_openai_tokens(usage_date, reserved_tokens, metadata):
        with connect(settings.database_url) as quota_connection:
            OpenAIDailyBudget(quota_connection).settle(
                usage_date, reserved_tokens, metadata,
            )

    if getattr(settings, "model_workload_groups_enabled", False):
        from ..services.grouped_models import WorkloadBriefClient
        client = WorkloadBriefClient(settings)
    elif summary_provider == "nvidia":
        client = NvidiaMeetingBriefClient(
            settings.nvidia_api_key, model=summary_model,
            base_url=settings.nvidia_base_url,
            min_interval_seconds=settings.meeting_brief_nvidia_min_interval_seconds,
        )
    elif summary_provider in {"groq", "gemini"}:
        from ..services.auxiliary_models import AuxiliaryMeetingBriefClient
        client = AuxiliaryMeetingBriefClient(settings, summary_provider)
    elif summary_provider == "mistral":
        client = MistralMeetingBriefClient(
            settings.mistral_api_key, model=summary_model,
            base_url=settings.mistral_base_url,
        )
    elif summary_provider == "openai":
        client = OpenAIMeetingBriefClient(
            settings.openai_api_key, model=summary_model,
            base_url=settings.openai_base_url,
            reserve_tokens=reserve_openai_tokens,
            settle_tokens=settle_openai_tokens,
            reserve_for_workload=lambda tokens, schema: reserve_openai_workload(settings, tokens, schema),
        )
    else:
        client = OpenRouterMeetingBriefClient(
            settings.openrouter_api_key, model=summary_model,
            base_url=settings.openrouter_base_url,
        )

    def check_monthly_budget() -> None:
        if summary_provider != "mistral":
            return
        with connect(settings.database_url) as quota_connection:
            usage = SummaryRepository(quota_connection).monthly_token_usage(
                summary_provider,
                summary_model,
            )
            if summary_provider == "mistral" and mistral_budget_reached(
                usage,
                **mistral_budget_values(settings),
            ):
                raise MonthlyTokenLimitReached("Mistral monthly credit limit reached")

    def record_token_usage(metadata: dict[str, Any]) -> None:
        with connect(settings.database_url) as quota_connection:
            if summary_provider in {"mistral", "nvidia"}:
                SummaryRepository(quota_connection).record_monthly_token_usage(
                    summary_provider, summary_model, metadata,
                )

    last_progress = {
        "status": "PROCESSING",
        "phase": "ANALYZING",
        "total_utterances": len(utterances),
        "processed_utterances": 0,
        "total_chunks": 0,
        "completed_chunks": 0,
    }

    def record_progress(progress: dict[str, Any]) -> None:
        nonlocal last_progress
        last_progress = dict(progress)
        with connect(settings.database_url) as progress_connection:
            MeetingBriefRepository(progress_connection).save_progress(
                broadcast_id,
                transcript_hash,
                provider=summary_provider,
                model=summary_model,
                prompt_version=PROMPT_VERSION,
                **last_progress,
            )

    def load_chunk(index: int, chunk_hash: str) -> dict[str, Any] | None:
        with connect(settings.database_url) as cache_connection:
            repository = MeetingBriefRepository(cache_connection)
            cached = repository.get_chunk_analysis(
                broadcast_id,
                chunk_hash,
                provider=summary_provider,
                model=summary_model,
                prompt_version=ANALYSIS_CACHE_VERSION,
            )
            if cached is None and summary_provider in {"nvidia", "openrouter", "openai", "groq", "gemini"}:
                # Preserve validated work if a report changes provider.
                alternatives = [
                    ("nvidia", settings.meeting_brief_nvidia_model),
                    ("openrouter", settings.meeting_brief_model),
                    ("openai", settings.meeting_brief_openai_model),
                ]
                from ..services.auxiliary_models import enabled_auxiliaries
                alternatives.extend((p, getattr(settings, p + "_aux_model")) for p in enabled_auxiliaries(settings))
                for alternate_provider, alternate_model in alternatives:
                    if alternate_provider == summary_provider:
                        continue
                    cached = repository.get_chunk_analysis(
                        broadcast_id,
                        chunk_hash,
                        provider=alternate_provider,
                        model=alternate_model,
                        prompt_version=ANALYSIS_CACHE_VERSION,
                    )
                    if cached is not None:
                        break
            return cached

    def save_chunk(
        index: int,
        chunk_hash: str,
        analysis: dict[str, Any],
        metadata: dict[str, Any],
    ) -> None:
        with connect(settings.database_url) as cache_connection:
            MeetingBriefRepository(cache_connection).save_chunk_analysis(
                broadcast_id,
                chunk_hash,
                index,
                analysis,
                metadata,
                provider=summary_provider,
                model=summary_model,
                prompt_version=ANALYSIS_CACHE_VERSION,
            )

    try:
        result = client.generate(
            meeting,
            utterances,
            live_topic_clusters=live_topic_clusters,
            before_request=check_monthly_budget,
            after_request=record_token_usage,
            on_progress=record_progress,
            load_chunk=load_chunk,
            save_chunk=save_chunk,
        )
    except (MonthlyTokenLimitReached, DailyTokenLimitReached):
        record_progress({**last_progress, "status": "DEFERRED", "phase": "TOKEN_LIMIT"})
        raise
    except Exception as exc:
        record_progress({**last_progress, "status": "FAILED", "phase": "RETRY_WAIT"})
        error_code = safe_brief_error_code(exc)
        with connect(settings.database_url) as connection:
            MeetingBriefRepository(connection).record_failure(
                broadcast_id,
                transcript_hash,
                provider=summary_provider,
                model=summary_model,
                prompt_version=PROMPT_VERSION,
                error=error_code,
                retry_hours=brief_retry_hours(exc),
            )
        raise
    enriched = enrich_brief(result.brief)
    from .report_finalization import initial_state
    enriched["finalization"] = initial_state()
    mapping_result = {"status": "NOT_APPLICABLE", "api_requests": 0}
    if summary_provider in {"nvidia", "openrouter", "openai", "groq", "gemini"}:
        enriched, mapping_result = map_unlinked_brief_once(enriched, client)
    with connect(settings.database_url) as connection:
        repository = MeetingBriefRepository(connection)
        saved = repository.save(
            broadcast_id,
            transcript_hash,
            int(snapshot.get("cursor") or 0),
            enriched,
            provider=summary_provider,
            model=summary_model,
            prompt_version=PROMPT_VERSION,
            usage_metadata=result.usage_metadata,
        )
        repository.clear_failure(
            broadcast_id,
            transcript_hash,
            provider=summary_provider,
            model=summary_model,
            prompt_version=PROMPT_VERSION,
        )
    return {
        "broadcast_id": str(broadcast_id),
        "status": "GENERATED",
        "transcript_hash": transcript_hash,
        "headline": saved["brief"].get("headline"),
        "topic_count": len(saved["brief"].get("topics", [])),
        "task_count": len(saved["brief"].get("tasks", [])),
        "api_requests": result.api_requests + int(mapping_result.get("api_requests") or 0),
        "live_topic_mapping": mapping_result,
    }


def mapping_candidate_ids(limit: int = 20) -> list[UUID]:
    settings = get_settings()
    with connect(settings.database_url) as connection:
        rows = connection.execute(
            """
            WITH latest AS (
                SELECT DISTINCT ON (brief.broadcast_id)
                       brief.broadcast_id, brief.brief, brief.generated_at, brief.id
                FROM meeting_briefs brief
                WHERE brief.provider IN ('mistral', 'nvidia', 'openrouter', 'openai', 'gemini', 'groq')
                ORDER BY brief.broadcast_id, brief.generated_at DESC, brief.id DESC
            )
            SELECT latest.broadcast_id
            FROM latest
            JOIN live_broadcasts broadcast ON broadcast.id = latest.broadcast_id
            WHERE broadcast.lifecycle_status = 'ENDED'
              AND (
                    broadcast.institution <> 'LEGISLATURE'
                    OR broadcast.committee_name = ANY(%s) OR broadcast.external_id = ANY(%s)
                  )
              AND (
                    COALESCE(
                        (latest.brief->'live_topic_lineage'->>'unmapped_cluster_count')::int,
                        0
                    ) + COALESCE(
                        (latest.brief->'live_topic_lineage'->>'ambiguous_cluster_count')::int,
                        0
                    ) > 0
                    OR (
                        latest.brief->'live_topic_assignment'->>'semantic_mapping_version'
                            = 'assembly-live-topic-mapping/1.0'
                        AND latest.brief->'live_topic_assignment'->>'semantic_mapping_status'
                            = 'COMPLETED'
                    )
                  )
              AND (COALESCE(latest.brief->'live_topic_assignment'->>'semantic_mapping_version','') <> %s
                   OR latest.brief->'live_topic_assignment'->>'semantic_mapping_status' = 'FAILED')
              AND COALESCE((latest.brief->'live_topic_assignment'->>'semantic_mapping_retry_after')::timestamptz,'-infinity') <= now()
            ORDER BY broadcast.ended_at DESC NULLS LAST
            LIMIT %s
            """,
            ([*TARGET_COMMITTEES, *NATIONAL_ASSEMBLY_BODIES], meeting_ids(), MAPPING_VERSION, limit),
        ).fetchall()
    return [row[0] for row in rows]


def map_existing_brief_one(
    broadcast_id: UUID, *, force: bool = False,
    provider_override: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    provider, model, _ = meeting_brief_identity(settings)
    if provider_override in {"openai", "groq", "gemini"}:
        provider, model, _ = meeting_brief_identity(settings, provider_override=provider_override)
    if not settings.ai_enrichment_enabled or provider not in {"nvidia", "openrouter", "openai", "groq", "gemini"}:
        raise RuntimeError("Meeting brief semantic mapping is not enabled")
    if getattr(settings, "model_workload_groups_enabled", False):
        from ..services.grouped_models import WorkloadBriefClient
        client = WorkloadBriefClient(settings)
    elif provider == "nvidia":
        client = NvidiaMeetingBriefClient(
            settings.nvidia_api_key, model=model,
            base_url=settings.nvidia_base_url,
            min_interval_seconds=settings.meeting_brief_nvidia_min_interval_seconds,
        )
    elif provider in {"groq", "gemini"}:
        from ..services.auxiliary_models import AuxiliaryMeetingBriefClient
        client = AuxiliaryMeetingBriefClient(settings, provider)
    elif provider == "openai":
        def reserve_tokens(estimated_tokens: int):
            require_openai_fallback(settings)
            with connect(settings.database_url) as quota_connection:
                return OpenAIDailyBudget(quota_connection).reserve(
                    estimated_tokens, settings.openai_daily_token_limit,
                )

        def settle_tokens(usage_date, reserved_tokens, metadata):
            with connect(settings.database_url) as quota_connection:
                OpenAIDailyBudget(quota_connection).settle(
                    usage_date, reserved_tokens, metadata,
                )

        client = OpenAIMeetingBriefClient(
            settings.openai_api_key,
            model=model,
            base_url=settings.openai_base_url,
            reserve_tokens=reserve_tokens,
            settle_tokens=settle_tokens,
            reserve_for_workload=lambda tokens, schema: reserve_openai_workload(settings, tokens, schema),
        )
    else:
        client = OpenRouterMeetingBriefClient(
            settings.openrouter_api_key,
            model=model,
            base_url=settings.openrouter_base_url,
        )
    with connect(settings.database_url) as connection:
        repository = MeetingBriefRepository(connection)
        saved = repository.latest(broadcast_id)
        if not saved:
            raise ValueError("meeting brief not found")
        before = saved["brief"].get("live_topic_lineage") or {}
    assignment = saved["brief"].get("live_topic_assignment") or {}
    if (
        assignment.get("semantic_mapping_version") == "assembly-live-topic-mapping/1.0"
        and assignment.get("semantic_mapping_status") == "COMPLETED"
        and not force
    ):
        mapped = revalidate_stored_semantic_mapping(saved["brief"])
        outcome = {
            "status": "REVALIDATED",
            "api_requests": 0,
            "assigned": int(
                mapped.get("live_topic_assignment", {}).get(
                    "semantic_assigned_count", 0,
                )
            ),
        }
    else:
        mapped, outcome = map_unlinked_brief_once(
            saved["brief"], client, force=force,
        )
    with connect(settings.database_url) as connection:
        repository = MeetingBriefRepository(connection)
        if mapped != saved["brief"]:
            saved = repository.update_brief(saved["brief_id"], mapped)
        after = saved["brief"].get("live_topic_lineage") or {}
    return {
        "broadcast_id": str(broadcast_id),
        **outcome,
        "before_unresolved": int(before.get("unmapped_cluster_count") or 0)
        + int(before.get("ambiguous_cluster_count") or 0),
        "after_unresolved": int(after.get("unmapped_cluster_count") or 0)
        + int(after.get("ambiguous_cluster_count") or 0),
    }


def map_existing_available(limit: int = 20) -> list[dict[str, Any]]:
    return [map_existing_brief_one(broadcast_id) for broadcast_id in mapping_candidate_ids(limit)]


def recent_openai_mapping_candidate() -> UUID | None:
    """Return one recent direct-OpenAI report still missing semantic mapping."""
    with connect(get_settings().database_url) as connection:
        row = connection.execute(
            """
            WITH recent AS MATERIALIZED (
                SELECT DISTINCT ON (b.broadcast_id)
                       b.broadcast_id, b.id, b.provider, l.ended_at
                FROM meeting_briefs b JOIN live_broadcasts l ON l.id=b.broadcast_id
                WHERE b.provider IN ('mistral', 'nvidia', 'openrouter', 'openai', 'gemini', 'groq')
                  AND l.lifecycle_status='ENDED' AND l.ended_at >= now() - interval '7 days'
                ORDER BY b.broadcast_id, b.generated_at DESC, b.id DESC
            ), latest AS MATERIALIZED (
                SELECT r.broadcast_id, r.ended_at, meeting_brief_payload(b.id,b.brief) AS brief
                FROM recent r JOIN meeting_briefs b ON b.id=r.id
                WHERE r.provider IN ('nvidia','openrouter','openai','gemini','groq')
            )
            SELECT latest.broadcast_id
            FROM latest
            WHERE NOT (latest.brief ? 'finalization')
              AND COALESCE(
                    (latest.brief->'live_topic_lineage'->>'unmapped_cluster_count')::int,
                    0
                  ) + COALESCE(
                    (latest.brief->'live_topic_lineage'->>'ambiguous_cluster_count')::int,
                    0
                  ) > 0
              AND (COALESCE(latest.brief->'live_topic_assignment'->>'semantic_mapping_version','') <> %s
                   OR latest.brief->'live_topic_assignment'->>'semantic_mapping_status' = 'FAILED')
              AND COALESCE((latest.brief->'live_topic_assignment'->>'semantic_mapping_retry_after')::timestamptz,'-infinity') <= now()
            ORDER BY latest.ended_at DESC
            LIMIT 1
            """,
            (MAPPING_VERSION,),
        ).fetchone()
    return row[0] if row else None


def openai_mapping_budget_available(settings: Any) -> bool:
    # Let pending report generation use the daily allowance first.
    with connect(settings.database_url) as connection:
        if getattr(settings, "model_workload_groups_enabled", False):
            from ..db.openai_group_budget import OpenAIGroupBudget
            usage = OpenAIGroupBudget(connection, "main").today()
        else:
            usage = OpenAIDailyBudget(connection).today()
    reserved = (
        usage["total_tokens"] + usage["unknown_tokens"]
        + usage["reserved_tokens"]
    )
    return settings.openai_daily_token_limit - reserved >= 150_000


def eligible_broadcast_ids(limit: int = 1) -> list[UUID]:
    settings = get_settings()
    provider, model, prompt_version = meeting_brief_identity(settings)
    with connect(settings.database_url) as connection:
        rows = connection.execute(
            f"""
            SELECT broadcast.id FROM live_broadcasts broadcast
            WHERE (
                    (broadcast.institution = 'LEGISLATURE' AND broadcast.source_system = 'assembly.webcast.go.kr')
                    OR (broadcast.institution = 'EXECUTIVE' AND broadcast.source_system = 'ktv.go.kr')
                  )
              AND lifecycle_status = 'ENDED'
              AND (
                    broadcast.institution <> 'LEGISLATURE'
                    OR broadcast.committee_name = ANY(%s) OR broadcast.external_id = ANY(%s)
                  )
              AND ended_at >= now() - interval '30 days'
              -- Start the provisional brief on the first worker cycle after
              -- ENDED. If a meeting resumes, the changed transcript cursor
              -- invalidates this cache and produces an updated brief.
              AND broadcast.ended_at <= now()
              AND EXISTS (
                  SELECT 1 FROM transcript_segments segment
                  WHERE segment.broadcast_id = broadcast.id AND segment.is_final = true
                    AND {transcript_source('broadcast', 'segment')}
              )
              AND NOT EXISTS (
                  SELECT 1 FROM executive_audio_chunks audio
                  WHERE audio.broadcast_id = broadcast.id
                    AND {audio_allowed('broadcast')}
                    AND audio.transcription_status <> 'TRANSCRIBED'
              )
              AND (
                  broadcast.institution <> 'EXECUTIVE'
                  OR (broadcast.capture_status = 'COMPLETED'
                      AND broadcast.ended_at <= now() - interval '2 minutes')
              )
              AND (%s = 'auto' OR NOT EXISTS (
                  SELECT 1 FROM meeting_brief_failures deferred_failure
                  WHERE deferred_failure.broadcast_id = broadcast.id
                    AND deferred_failure.provider = %s
                    AND deferred_failure.model = %s
                    AND deferred_failure.prompt_version = %s
                    AND deferred_failure.retry_after > now()
              ))
              AND NOT EXISTS (
                  SELECT 1 FROM meeting_briefs current_brief
                  WHERE current_brief.broadcast_id = broadcast.id
                    AND current_brief.provider = %s
                    AND current_brief.model = %s
                    AND current_brief.prompt_version = %s
                    AND current_brief.brief->>'meeting_session_version' = %s
                    AND current_brief.brief ? 'live_topic_assignment'
                    AND current_brief.source_last_event_cursor =
                        broadcast.source_last_event_cursor
              )
              -- Automatic provider rotation handles unfinished reports only.
              -- Prompt changes use explicit, reviewed backfills so an old
              -- completed report does not consume the live-cycle budget.
              AND (
                  %s NOT IN ('openai', 'auto')
                  OR NOT EXISTS (
                      SELECT 1 FROM meeting_briefs finished_brief
                      WHERE finished_brief.broadcast_id = broadcast.id
                        AND finished_brief.provider IN ('mistral', 'nvidia', 'openrouter', 'openai', 'gemini', 'groq')
                        AND finished_brief.prompt_version LIKE 'assembly-meeting-brief/%%'
                        AND finished_brief.brief->>'meeting_session_version' = %s
                        AND finished_brief.brief ? 'live_topic_assignment'
                        AND finished_brief.source_last_event_cursor =
                            broadcast.source_last_event_cursor
                  )
              )
            ORDER BY ended_at DESC NULLS LAST
            LIMIT %s
            """,
            (
                [*TARGET_COMMITTEES, *NATIONAL_ASSEMBLY_BODIES],
                meeting_ids(),
                str(settings.meeting_brief_provider or provider).lower(),
                provider,
                model,
                prompt_version,
                provider,
                model,
                prompt_version,
                SESSION_VERSION,
                str(settings.meeting_brief_provider or provider).lower(),
                SESSION_VERSION,
                limit,
            ),
        ).fetchall()
    return [row[0] for row in rows]


def openrouter_quota_exhausted(
    settings: Any, exc: Exception | None = None,
) -> bool:
    if openrouter_brief_has_capacity(settings) is False:
        return True
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        response = exc.response
        if response.status_code == 429:
            try:
                error = response.json().get("error") or {}
                return str(error.get("message") or "") == "global_daily_operational_limit"
            except (ValueError, AttributeError):
                return False
    return False


def next_brief_provider(
    settings: Any, failed_provider: str, exc: Exception,
) -> str | None:
    if getattr(settings, "model_workload_groups_enabled", False):
        return None
    from ..services.auxiliary_models import enabled_auxiliaries
    extras = enabled_auxiliaries(settings)
    if failed_provider == "nvidia":
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            if exc.response.status_code == 429:
                global _nvidia_retry_after
                _nvidia_retry_after = time.monotonic() + 120.0
        if openrouter_brief_has_capacity(settings) is not False:
            return "openrouter"
        return extras[0] if extras else ("openai" if settings.openai_api_key else None)
    if failed_provider == "openrouter":
        if extras:
            return extras[0]
        return "openai" if settings.openai_api_key and openrouter_quota_exhausted(settings, exc) else None
    if failed_provider in extras:
        index = extras.index(failed_provider) + 1
        if index < len(extras):
            return extras[index]
        return "openai" if settings.openai_api_key and openrouter_brief_has_capacity(settings) is False else None
    return None


def process_available(limit: int = 1) -> list[dict[str, Any]]:
    results = []
    completed = 0
    candidate_limit = min(20, max(5, limit * 5))
    for broadcast_id in eligible_broadcast_ids(candidate_limit):
        settings = get_settings()
        automatic = str(settings.meeting_brief_provider or "").lower() == "auto"
        provider = meeting_brief_identity(settings)[0] if automatic else ""
        failed_providers: list[str] = []
        while True:
            try:
                result = generate_one(
                    broadcast_id,
                    provider_override=provider if automatic else None,
                )
                if automatic and result.get('status') == 'DEFERRED':
                    next_provider = next_brief_provider(settings, provider, RuntimeError('provider deferred'))
                    if next_provider and next_provider not in failed_providers:
                        failed_providers.append(provider)
                        provider = next_provider
                        continue
                if failed_providers:
                    result["fallback_from"] = failed_providers
                results.append(result)
                if result.get("status") != "CACHED":
                    completed += 1
                break
            except (MonthlyTokenLimitReached, DailyTokenLimitReached) as exc:
                results.append({
                    "broadcast_id": str(broadcast_id),
                    "status": (
                        "DAILY_TOKEN_LIMIT"
                        if isinstance(exc, DailyTokenLimitReached)
                        else "MONTHLY_TOKEN_LIMIT"
                    ),
                    "provider": provider,
                })
                completed = limit
                break
            except Exception as exc:
                next_provider = (
                    next_brief_provider(settings, provider, exc)
                    if automatic else None
                )
                if next_provider and next_provider not in failed_providers:
                    failed_providers.append(provider)
                    provider = next_provider
                    continue
                results.append({
                    "broadcast_id": str(broadcast_id),
                    "status": "FAILED",
                    "provider": provider or None,
                    "fallback_from": failed_providers,
                    "error": safe_brief_error_code(exc),
                })
                completed += 1
                break
        if completed >= limit:
            break
    if completed == 0 and all(
        item.get("status") == "CACHED" for item in results
    ):
        try:
            candidate = recent_openai_mapping_candidate()
            if candidate and (getattr(get_settings(), "model_workload_groups_enabled", False) or openrouter_brief_has_capacity(get_settings()) is False):
                from ..services.auxiliary_models import enabled_auxiliaries
                fallback_pool = enabled_auxiliaries(get_settings())
                if openai_mapping_budget_available(get_settings()):
                    fallback_pool.append("openai")
                for index, fallback_provider in enumerate(fallback_pool):
                    try:
                        mapped = map_existing_brief_one(candidate, provider_override=fallback_provider)
                        results.append({"workload":"LIVE_TOPIC_MAPPING", **mapped})
                        if mapped.get("status") not in {"FAILED", "DEFERRED"}:
                            break
                    except Exception:
                        if index == len(fallback_pool) - 1:
                            raise
        except Exception as exc:
            results.append({
                "workload": "LIVE_TOPIC_MAPPING",
                "status": "FAILED",
                "error": safe_brief_error_code(exc),
            })
    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate evidence-backed meeting briefs for ended broadcasts"
    )
    parser.add_argument("--broadcast-id", type=UUID)
    # Regenerating legacy reports can be expensive; process one per cycle.
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--interval", type=float, default=60.0)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--map-unlinked", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.limit <= 20:
        parser.error("limit must be between 1 and 20")
    if not 10 <= args.interval <= 3600:
        parser.error("interval must be between 10 and 3600 seconds")
    apply_migrations(get_settings().database_url)
    if args.map_unlinked:
        output = (
            [map_existing_brief_one(args.broadcast_id, force=args.force)]
            if args.broadcast_id
            else map_existing_available(args.limit)
        )
        print(
            json.dumps(
                {"event": "meeting_brief.map_unlinked", "items": output},
                ensure_ascii=False,
            ),
            flush=True,
        )
        return
    if not args.broadcast_id and not args.once:
        from threading import Thread
        from ..db.read_projection_cache import projection_cache
        from .live_discussion_worker import follow_live
        projection_cache.configure_report_worker()
        Thread(target=follow_live, name="live-discussion-poll", daemon=True).start()
    while True:
        if not args.broadcast_id:
            from .report_finalization import process_available as finalize_available
            finalizations = finalize_available()
            print(json.dumps({'event': 'meeting_brief.finalization', 'items': finalizations}, ensure_ascii=False), flush=True)
        if not args.broadcast_id:
            from .live_discussion_worker import process_available as live_discussion_available
            try:
                live_groups = live_discussion_available(include_live=args.once)
                print(json.dumps({'event':'live_discussion.run','items':live_groups}, ensure_ascii=False),flush=True)
            except Exception as exc:
                print(json.dumps({'event':'live_discussion.error','error':safe_brief_error_code(exc)}),flush=True)
        output = (
            [generate_one(args.broadcast_id, force=args.force)]
            if args.broadcast_id
            else process_available(args.limit)
        )
        print(
            json.dumps(
                {"event": "meeting_brief.run", "items": output}, ensure_ascii=False
            ),
            flush=True,
        )
        if not args.broadcast_id:
            from .report_finalization import process_available as finalize_available
            finalizations = finalize_available()
            print(json.dumps({'event': 'meeting_brief.finalization', 'items': finalizations}, ensure_ascii=False), flush=True)
        structure_items, review_items = [], []
        foreground_failed = False
        if not args.broadcast_id and not any(x.get("status") in {"PROCESSING", "DEFERRED"} for x in output):
            try:
                from .topic_structure_worker import process_available as structure_available
                structure_items = structure_available()
                print(json.dumps({"event": "topic_structure.run", "items": structure_items},
                                 ensure_ascii=False), flush=True)
                from .structure_review_worker import process_available as review_available
                review_items = review_available()
                print(json.dumps({"event": "structure_review.run", "items": review_items},
                                 ensure_ascii=False), flush=True)
                from .ontology_review_worker import process_available as ontology_available
                print(json.dumps({"event": "ontology_review.run", "items": ontology_available()},
                                 ensure_ascii=False), flush=True)
            except Exception as exc:
                foreground_failed = True
                print(json.dumps({"event": "topic_structure.error", "error": safe_brief_error_code(exc)}), flush=True)
        if (not args.broadcast_id and not foreground_failed
                and narrative_backfill_ready(output, structure_items, review_items)):
            try:
                from .narrative_jobs import process_due as narrative_due
                resumed = narrative_due()
                if resumed:
                    print(json.dumps({'event': 'structured_narrative.resume', 'items': resumed},
                                     ensure_ascii=False), flush=True)
            except Exception as exc:
                print(json.dumps({'event': 'structured_narrative.error', 'error': safe_brief_error_code(exc)}), flush=True)
        if args.once or args.broadcast_id:
            return
        print(json.dumps({"event": "meeting_brief.projection_cache", **projection_cache.stats()}), flush=True)
        from ..services.narrative_retry import progress_poll_delay
        time.sleep(progress_poll_delay(args.interval, finalizations if not args.broadcast_id else []))


if __name__ == "__main__":
    main()
