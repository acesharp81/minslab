import os
import unittest
from datetime import timedelta

import psycopg

from app.db.official_integration_job_repository import OfficialIntegrationJobRepository


@unittest.skipUnless(os.getenv("WATCH_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class IntegrationRetryTests(unittest.TestCase):
    def test_stability_date_is_distinct_from_transport_backoff(self):
        with psycopg.connect(os.environ["WATCH_TEST_DATABASE_URL"]) as c:
            c.execute("""
                CREATE TEMP TABLE meeting_official_integration_jobs (
                  id int, status text, last_error text, next_attempt_at timestamptz, lease_owner text,
                  lease_expires_at timestamptz, updated_at timestamptz, attempt_count int, official_document_id int);
                CREATE TEMP TABLE official_transcript_documents (
                  id int, source_document_version_id int, publication_stage text, retrieved_at timestamptz);
                CREATE TEMP TABLE source_document_versions (id int, retrieved_at timestamptz);
                INSERT INTO meeting_official_integration_jobs (id,attempt_count,official_document_id) VALUES (1,1,2);
                INSERT INTO official_transcript_documents VALUES (2,3,'TEMPORARY',now());
                INSERT INTO source_document_versions VALUES (3,now()-interval '7 minutes')
            """)
            repo = OfficialIntegrationJobRepository(c)
            query = "SELECT next_attempt_at-now() FROM meeting_official_integration_jobs"
            repo.retry(1, "TEMPORARY_STABILITY_WINDOW", stability_window=timedelta(minutes=30))
            self.assertEqual(c.execute(query).fetchone()[0], timedelta(minutes=23))
            repo.retry(1, "TimeoutError")
            self.assertEqual(c.execute(query).fetchone()[0], timedelta(minutes=1))
