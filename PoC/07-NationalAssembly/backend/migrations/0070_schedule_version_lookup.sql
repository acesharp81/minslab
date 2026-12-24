-- Read just the range and version selector before fetching calendar details.
CREATE INDEX IF NOT EXISTS schedule_version_lookup_idx
    ON schedule_entries (scheduled_date)
    INCLUDE (source_record_key, source_document_version_id, created_at, id);
