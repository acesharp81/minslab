-- Retrieve only the latest revision that was visible at the requested event cursor.
CREATE INDEX IF NOT EXISTS transcript_segment_cursor_desc_idx
    ON transcript_segment_revisions (segment_id, event_cursor DESC);
