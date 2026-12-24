-- Additive privileges only. Object ownership, DDL and schema migrations stay with the installer.
GRANT SELECT, INSERT, UPDATE ON live_broadcasts, live_broadcast_source_versions,
  meetings, meeting_sources, meeting_versions, schedule_entries, source_document_versions,
  source_documents, transcript_segment_revisions, transcript_segments, transcript_source_sessions,
  executive_audio_chunks, audio_usage_events TO poc07_runtime_capture;
GRANT SELECT ON meeting_external_ids TO poc07_runtime_capture;
-- Recess and resumption apply to the open watch episode as well as the broadcast.
GRANT SELECT, INSERT, UPDATE ON watch_broadcast_signals, watch_meeting_boundaries TO poc07_runtime_capture;
GRANT SELECT (id, broadcast_id) ON watch_sessions TO poc07_runtime_capture;
GRANT SELECT, UPDATE (status, boundary_id) ON watch_topic_episodes TO poc07_runtime_capture;

-- Public reporting and personalized watch data use different access paths.
DO $grant$
DECLARE obj record;
BEGIN
  FOR obj IN SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace
    AND relkind IN ('r','v','p') AND relname <> 'schema_migrations'
    AND relname NOT LIKE 'poc11_%'
  LOOP
    IF starts_with(obj.relname, 'watch_') OR obj.relname='notification_outbox' THEN
      EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO poc07_runtime_api, poc07_runtime_watch', obj.relname);
    ELSE
      EXECUTE format('GRANT SELECT ON %I TO poc07_runtime_api, poc07_runtime_watch', obj.relname);
      EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO poc07_runtime_processing', obj.relname);
    END IF;
  END LOOP;
END
$grant$;
GRANT SELECT ON watch_sessions, watch_topic_episodes, watch_meeting_boundaries,
  watch_episode_detections, watch_detection_events, watch_rules TO poc07_runtime_processing;
GRANT INSERT, UPDATE, DELETE ON topic_reports, topic_report_daily_usage, topic_report_global_daily_usage,
  transcript_speaker_overrides, live_regression_audits, official_speaker_review_decisions TO poc07_runtime_api;
GRANT INSERT, UPDATE ON llm_provider_daily_usage, llm_provider_monthly_token_usage,
  llm_provider_token_usage_events, model_provider_cooldowns, openai_daily_token_usage,
  openai_group_daily_usage, openai_credit_grant_usage, shared_model_reservations, shared_solar_grant_usage
  TO poc07_runtime_api, poc07_runtime_watch;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO poc07_runtime_capture,
  poc07_runtime_watch, poc07_runtime_api, poc07_runtime_processing;
