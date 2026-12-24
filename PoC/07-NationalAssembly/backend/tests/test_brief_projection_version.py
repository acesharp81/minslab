import os
import unittest
import psycopg

from app.services.brief_projection import STRUCTURE_VERSION, VERSION


@unittest.skipUnless(os.getenv("WATCH_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class VersionTests(unittest.TestCase):
    def test_only_latest_brief_controls_preparation(self):
        with psycopg.connect(os.environ["WATCH_TEST_DATABASE_URL"]) as db:
            db.execute("""
                CREATE TEMP TABLE live_broadcasts(id int, institution text, lifecycle_status text);
                CREATE TEMP TABLE meeting_brief_progress(broadcast_id int, status text);
                CREATE TEMP TABLE meeting_briefs(id int, broadcast_id int, provider text, generated_at int);
                CREATE TEMP TABLE meeting_topic_structures(id int, meeting_brief_id int, version text, status text);
                CREATE TEMP VIEW meeting_topic_structure_batches AS
                    SELECT 1 AS id, 3 AS structure_id, 'READY' AS status, 1 AS created_at;
                CREATE TEMP TABLE meeting_brief_finalization_state(meeting_brief_id int);
                CREATE TEMP TABLE transcript_speaker_overrides(id int, broadcast_id int);
                CREATE TEMP TABLE broadcast_official_publications(id int, broadcast_id int, meeting_id int, conference_id int);
                CREATE TEMP TABLE official_transcript_documents(id int, meeting_id int, conference_id int);
                CREATE TEMP TABLE meeting_official_integration_jobs(id int, broadcast_id int);
                CREATE TEMP TABLE meeting_official_integrations(id int, broadcast_id int);
                CREATE TEMP TABLE meeting_official_change_reports(id int, integration_id int);
                INSERT INTO live_broadcasts VALUES (1, 'LEGISLATURE', 'ENDED');
                INSERT INTO meeting_brief_progress VALUES (1, 'COMPLETED');
                INSERT INTO meeting_briefs VALUES (1, 1, 'openai', 1), (2, 1, 'openai', 2);
            """)
            db.execute("INSERT INTO meeting_topic_structures VALUES (1,1,%s,'PROCESSING'),(3,2,%s,'READY')",
                       (STRUCTURE_VERSION, STRUCTURE_VERSION))
            args = (1, STRUCTURE_VERSION)
            first = db.execute(VERSION, args).fetchone()
            self.assertIsNotNone(first)
            db.execute("INSERT INTO meeting_official_integrations VALUES (2,1)")
            self.assertNotEqual(db.execute(VERSION, args).fetchone(), first)
            db.execute("UPDATE meeting_topic_structures SET status='PROCESSING' WHERE meeting_brief_id=2")
            self.assertIsNone(db.execute(VERSION, args).fetchone())
            db.execute("UPDATE meeting_topic_structures SET status='READY'")
            db.execute("UPDATE live_broadcasts SET lifecycle_status='LIVE'")
            self.assertIsNone(db.execute(VERSION, args).fetchone())
