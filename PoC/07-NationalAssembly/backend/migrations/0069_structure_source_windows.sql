-- Preserve the exact historical source and model request. Older readers use
-- the same windowed read projection as the worker, including official matching.
ALTER TABLE meeting_topic_structures ADD COLUMN original_source_snapshot jsonb;
ALTER TABLE meeting_structure_requests ADD COLUMN window_request jsonb;
CREATE OR REPLACE VIEW meeting_topic_structure_batches AS
 SELECT a.id,a.structure_id,a.batch_index,a.attempt,a.status,
        COALESCE(r.window_request,r.request_snapshot) AS request_snapshot,
        a.response,a.usage_metadata,a.error_code,a.created_at
 FROM meeting_topic_structure_attempts a JOIN meeting_structure_requests r USING(request_hash);
