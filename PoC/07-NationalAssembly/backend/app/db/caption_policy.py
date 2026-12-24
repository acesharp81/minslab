"""Shared SQL for automatic audio capture and the public meeting transcript.

Aliases passed here are constants defined at the call sites, never request data.
Keep the evidence sets of reports produced before the cutover unchanged.
"""
from datetime import datetime, timezone

POLICY_START = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)


def audio_allowed(alias: str) -> str:
    return f"""({alias}.institution = 'EXECUTIVE' OR (
        {alias}.institution = 'LEGISLATURE'
        AND {alias}.caption_source_status = 'UNAVAILABLE'
        AND {alias}.caption_websocket_url IS NULL
        AND {alias}.last_official_caption_received_at IS NULL
        AND {alias}.active_transcript_source = 'AI_STT'
    ))"""


def transcript_source(broadcast: str, segment: str) -> str:
    # Segment rows and audio are immutable. Exclude old fallback transcriptions
    # from the projections of caption-supported meetings, including deltas.
    return f"""(left({segment}.source_segment_id,4) <> 'stt-'
        OR {broadcast}.source_system <> 'assembly.webcast.go.kr'
        OR {broadcast}.detected_at < TIMESTAMPTZ '{POLICY_START.isoformat()}'
        OR {audio_allowed(broadcast)})"""
