import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock

import psycopg
from app.db.session_maintenance import archive_claims, maintain_sessions
from app.ingestion.summary_worker import retire_superseded_waits
from app.ingestion.executive_caption_worker import recess_window


class CitationTest(unittest.TestCase):
    def test_evidence_and_fallback_are_distinct(self):
        claims = archive_claims([(1,"A","원문","정책","교통","교통 정책 전환이 필요하다고 말했다."),
                                 (2,"B","지원이 필요하다","지원",None,None)])
        self.assertEqual(claims[0]['evidence_ids'], ['1'])
        self.assertTrue(claims[1]['title'].endswith("발언 발췌"))


@unittest.skipUnless(os.getenv("WATCH_TEST_DATABASE_URL"), "needs ephemeral PG")
class LifecycleCleanup(unittest.TestCase):
    def test_retire_only_closed_unchanged(self):
        with psycopg.connect(os.environ["WATCH_TEST_DATABASE_URL"]) as db:
            db.execute("""
                CREATE TEMP TABLE live_broadcasts(id int, lifecycle_status text, ended_at timestamptz,
                  source_system text, source_last_event_cursor int,last_seen_at timestamptz,last_official_caption_received_at timestamptz);
                CREATE TEMP TABLE meeting_brief_progress(broadcast_id int,status text);
                CREATE TEMP TABLE watch_sessions(id int,broadcast_id int,status text,updated_at timestamptz,
                  last_matched_at timestamptz,report_summary_requested_at timestamptz);
                CREATE TEMP TABLE watch_topic_episodes(session_id int,status text);
                CREATE TEMP TABLE watch_broadcast_signals(broadcast_id int,state text,observed_at timestamptz);
                CREATE TEMP TABLE watch_meeting_boundaries(broadcast_id int,kind text,occurred_at timestamptz,evidence jsonb);
                CREATE TEMP TABLE watch_summary_versions(session_id int,status text);
                CREATE TEMP TABLE transcript_utterance_summary_failures(broadcast_id int,content_hash text,
                  prompt_version text,last_error text,retry_after timestamptz,updated_at timestamptz);
                CREATE TEMP TABLE transcript_utterance_summaries(broadcast_id int,content_hash text,prompt_version text);
                INSERT INTO live_broadcasts SELECT k,CASE WHEN k=2 THEN 'LIVE' ELSE 'ENDED' END,
                   now()-interval '2 hours','assembly.webcast.go.kr',50,now()-interval '1 hour',null FROM generate_series(1,4) k;
                INSERT INTO watch_sessions SELECT k,k,'LIVE',now(),now(),null FROM generate_series(1,4) k;
                INSERT INTO watch_broadcast_signals VALUES (2,'RECESS',now()),(3,'RECESS',now());
                INSERT INTO watch_topic_episodes VALUES (4,'WAITING');
                INSERT INTO watch_meeting_boundaries VALUES(2,'RECESS',now()-interval '5 minutes','{"method":"OFFICIAL_STATUS"}');
                INSERT INTO meeting_brief_progress VALUES (1,'COMPLETED');
                INSERT INTO transcript_utterance_summary_failures SELECT 1,x,'v','BUDGET_WAIT',now(),now()
                    FROM unnest(ARRAY['kept','obsolete']) x;
            """)
            self.assertEqual(maintain_sessions(db),(1,0))
            self.assertEqual(maintain_sessions(db),(0,0))
            u = [dict(content_hash="kept")]
            self.assertEqual(retire_superseded_waits(db,1,42,u),0)
            self.assertEqual(retire_superseded_waits(db,1,50,u),1)
            self.assertEqual(retire_superseded_waits(db,1,50,u),0)
            self.assertEqual(db.execute("select content_hash from transcript_utterance_summary_failures where last_error='BUDGET_WAIT'").fetchall(),[("kept",)])
            n = db.execute("select now()").fetchone()[0]
            self.assertEqual(recess_window(db,2,n-timedelta(seconds=75),n,n,False),"PAUSE")
            self.assertEqual(recess_window(db,2,n-timedelta(seconds=400),n,n,False),"KEEP")
            db.execute("update watch_broadcast_signals set state='LIVE'")
            self.assertEqual(recess_window(db,2,n-timedelta(seconds=75),n,n,False),"KEEP")
