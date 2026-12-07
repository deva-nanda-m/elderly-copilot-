"""
Comprehensive Test Suite for Weekly Sentiment Analysis PDF Reports & Caregiver Access Control.
"""

import asyncio
import os
import secrets
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("GEMINI_API_KEY", "test_dummy_key_for_unit_tests")
os.environ.setdefault("PROACTIVE_SCHEDULER_ENABLED", "0")
os.environ.setdefault("WEEKLY_REPORT_SCHEDULER_ENABLED", "0")

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi.testclient import TestClient
from main import app
import database.mongodb as mongodb_mod
import backend.database.mongodb as backend_mongodb_mod
import sentiment.database as sent_db_mod
import backend.sentiment.database as backend_sent_db_mod
import sentiment.weekly_reports as weekly_mod
import backend.sentiment.weekly_reports as backend_weekly_mod
from database.mongodb import CentralDatabase
from database.schemas import CaregiverInDB, ElderInDB
from auth.security import create_caregiver_access_token, hash_password
from sentiment.database import init_db, save_sentiment_record, list_weekly_reports_for_elder
from sentiment.weekly_reports import (
    REPORT_TZ,
    compute_weekly_sentiment_analytics,
    generate_weekly_sentiment_report,
    run_weekly_sentiment_report_cycle,
)


class TestWeeklySentimentReports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.tmp_path = Path(cls._tmp_dir.name)
        cls.central_db_path = cls.tmp_path / "test_central.db"
        cls.sent_db_path = cls.tmp_path / "test_sentiment.db"
        cls.reports_dir = cls.tmp_path / "reports"

        cls.central_db = CentralDatabase(mongo_uri="", sqlite_path=cls.central_db_path, auto_backfill=False)
        init_db(cls.sent_db_path)

        cls._orig_global_central = mongodb_mod._global_central_db
        cls._orig_backend_global_central = backend_mongodb_mod._global_central_db
        cls._orig_sent_db_path = sent_db_mod.DEFAULT_DB_PATH
        cls._orig_backend_sent_db_path = backend_sent_db_mod.DEFAULT_DB_PATH
        cls._orig_reports_dir = weekly_mod.DEFAULT_REPORTS_DIR
        cls._orig_backend_reports_dir = backend_weekly_mod.DEFAULT_REPORTS_DIR

        mongodb_mod._global_central_db = cls.central_db
        backend_mongodb_mod._global_central_db = cls.central_db
        sent_db_mod.DEFAULT_DB_PATH = cls.sent_db_path
        backend_sent_db_mod.DEFAULT_DB_PATH = cls.sent_db_path
        weekly_mod.DEFAULT_REPORTS_DIR = cls.reports_dir
        backend_weekly_mod.DEFAULT_REPORTS_DIR = cls.reports_dir

        cls.client = TestClient(app)

        cls.elder_1 = f"elder_wsr_1_{secrets.token_hex(4)}"
        cls.elder_2 = f"elder_wsr_2_{secrets.token_hex(4)}"
        cls.cg_1 = f"cg_wsr_1_{secrets.token_hex(4)}"
        cls.cg_2 = f"cg_wsr_2_{secrets.token_hex(4)}"

        cls.central_db.save_elder(ElderInDB(
            elder_id=cls.elder_1,
            login_identifier="wsr_elder_1",
            name="Madhavan Nair",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code="CARE-WSR1",
            gender="male",
            age=80,
        ))
        cls.central_db.save_elder(ElderInDB(
            elder_id=cls.elder_2,
            login_identifier="wsr_elder_2",
            name="Sarada Amma",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code="CARE-WSR2",
            gender="female",
            age=76,
        ))
        cls.central_db.save_caregiver(CaregiverInDB(
            caregiver_id=cls.cg_1,
            email="wsr.cg1@test.local",
            name="Caregiver One",
            hashed_password=hash_password("Pass123!"),
        ))
        cls.central_db.save_caregiver(CaregiverInDB(
            caregiver_id=cls.cg_2,
            email="wsr.cg2@test.local",
            name="Caregiver Two",
            hashed_password=hash_password("Pass123!"),
        ))
        cls.central_db.link_caregiver_to_elder(cls.cg_1, cls.elder_1)
        cls.central_db.link_caregiver_to_elder(cls.cg_2, cls.elder_2)

        cls.cg_1_token = create_caregiver_access_token(cls.cg_1, "wsr.cg1@test.local", "Caregiver One")
        cls.cg_2_token = create_caregiver_access_token(cls.cg_2, "wsr.cg2@test.local", "Caregiver Two")

        # Seed two completed weeks for elder_1 in Asia/Kolkata:
        # Week A (previous): 2026-11-23 (Mon) .. 2026-11-29 (Sun)
        # Week B (target):   2026-11-30 (Mon) .. 2026-12-06 (Sun)
        cls.prev_week_start = date(2026, 11, 23)
        cls.prev_week_end = date(2026, 11, 29)
        cls.curr_week_start = date(2026, 11, 30)
        cls.curr_week_end = date(2026, 12, 6)

        # Week A records (4 records across 2 sessions)
        prev_samples = [
            ("2026-11-24T09:00:00+05:30", "sess_p1", "Feeling happy today", "positive", "happy", 0.90),
            ("2026-11-24T10:00:00+05:30", "sess_p1", "Had a nice morning", "positive", "calm", 0.85),
            ("2026-11-26T18:00:00+05:30", "sess_p2", "Feeling okay", "neutral", "calm", 0.78),
            ("2026-11-28T20:00:00+05:30", "sess_p2", "Missing family a little", "negative", "lonely", 0.82),
        ]
        for idx, (ts, sess, txt, sent, emo, conf) in enumerate(prev_samples):
            save_sentiment_record(
                elder_id=cls.elder_1,
                session_id=sess,
                text=txt,
                language="english",
                sentiment=sent,
                emotion=emo,
                confidence=conf,
                explanation="Test record",
                timestamp=ts,
                idempotency_key=f"prev_{idx}",
                db_path=cls.sent_db_path,
            )

        # Week B records (5 records across 3 sessions)
        curr_samples = [
            ("2026-11-30T08:30:00+05:30", "sess_c1", "I feel lonely at home", "negative", "lonely", 0.91),
            ("2026-12-01T11:00:00+05:30", "sess_c2", "I feel lonely again", "negative", "lonely", 0.88),
            ("2026-12-02T14:00:00+05:30", "sess_c2", "Worried about knee pain", "negative", "anxious", 0.80),
            ("2026-12-04T09:00:00+05:30", "sess_c3", "Feeling calm now", "neutral", "calm", 0.76),
            ("2026-12-05T19:00:00+05:30", "sess_c3", "Happy my daughter called", "positive", "happy", 0.95),
        ]
        for idx, (ts, sess, txt, sent, emo, conf) in enumerate(curr_samples):
            save_sentiment_record(
                elder_id=cls.elder_1,
                session_id=sess,
                text=txt,
                language="english",
                sentiment=sent,
                emotion=emo,
                confidence=conf,
                explanation="Test record",
                timestamp=ts,
                idempotency_key=f"curr_{idx}",
                db_path=cls.sent_db_path,
            )

        # Outside-window record (2026-12-07 00:05 IST -> next Monday, must NOT be included in Week B)
        save_sentiment_record(
            elder_id=cls.elder_1,
            session_id="sess_out",
            text="Next week message",
            language="english",
            sentiment="positive",
            emotion="happy",
            confidence=0.99,
            explanation="Outside week",
            timestamp="2026-12-07T00:05:00+05:30",
            idempotency_key="out_1",
            db_path=cls.sent_db_path,
        )

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        mongodb_mod._global_central_db = cls._orig_global_central
        backend_mongodb_mod._global_central_db = cls._orig_backend_global_central
        sent_db_mod.DEFAULT_DB_PATH = cls._orig_sent_db_path
        backend_sent_db_mod.DEFAULT_DB_PATH = cls._orig_backend_sent_db_path
        weekly_mod.DEFAULT_REPORTS_DIR = cls._orig_reports_dir
        backend_weekly_mod.DEFAULT_REPORTS_DIR = cls._orig_backend_reports_dir
        cls._tmp_dir.cleanup()

    def test_01_weekly_date_filtering_calculations_and_previous_week_comparison(self):
        analytics = compute_weekly_sentiment_analytics(
            elder_id=self.elder_1,
            elder_name="Madhavan Nair",
            week_start=self.curr_week_start,
            week_end=self.curr_week_end,
            db_path=self.sent_db_path,
        )
        curr = analytics["current_week"]
        self.assertEqual(curr["total_messages"], 5)
        self.assertEqual(curr["total_sessions"], 3)
        self.assertFalse(curr["insufficient_data"])
        self.assertEqual(curr["sentiment_counts"]["negative"], 3)
        self.assertEqual(curr["sentiment_counts"]["positive"], 1)
        self.assertEqual(curr["sentiment_counts"]["neutral"], 1)
        self.assertEqual(curr["emotion_counts"]["lonely"], 2)
        self.assertEqual(curr["dominant_sentiment"], "negative")
        self.assertEqual(curr["dominant_emotion"], "lonely")
        self.assertEqual(len(curr["daily_trends"]), 7)

        comp = analytics["previous_week_comparison"]
        self.assertTrue(comp["comparable"])
        self.assertEqual(comp["previous_total_messages"], 4)
        self.assertEqual(comp["message_count_delta"], 1)
        # Prev negative = 25.0%, curr negative = 60.0% -> +35.0 pp
        self.assertEqual(comp["negative_pct_delta"], 35.0)
        self.assertIn("NOT a medical", analytics["limitations"][0])

    def test_02_empty_and_insufficient_data_handling(self):
        # elder_2 has 0 records
        analytics_empty = compute_weekly_sentiment_analytics(
            elder_id=self.elder_2,
            elder_name="Sarada Amma",
            week_start=self.curr_week_start,
            week_end=self.curr_week_end,
            db_path=self.sent_db_path,
        )
        self.assertEqual(analytics_empty["current_week"]["total_messages"], 0)
        self.assertTrue(analytics_empty["current_week"]["insufficient_data"])
        self.assertFalse(analytics_empty["previous_week_comparison"]["comparable"])

        meta, existed = generate_weekly_sentiment_report(
            elder_id=self.elder_2,
            elder_name="Sarada Amma",
            week_start=self.curr_week_start,
            week_end=self.curr_week_end,
            db_path=self.sent_db_path,
            reports_dir=self.reports_dir,
        )
        self.assertFalse(existed)
        self.assertTrue(meta["insufficient_data"])
        pdf_bytes = Path(meta["file_path"]).read_bytes()
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

    def test_03_pdf_generation_and_duplicate_prevention_on_scheduler_restart(self):
        # Add an unlinked elder with sentiment data AND a linked elder with 0 weekly messages:
        # neither should receive an automatic background report.
        unlinked_id = f"elder_wsr_unlinked_{secrets.token_hex(3)}"
        self.central_db.save_elder(ElderInDB(
            elder_id=unlinked_id,
            login_identifier="wsr_unlinked",
            name="Unlinked Elder",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code="CARE-WSRU",
        ))
        save_sentiment_record(
            elder_id=unlinked_id,
            session_id="sess_u1",
            text="Hello",
            language="english",
            sentiment="neutral",
            emotion="calm",
            confidence=0.8,
            explanation="Test",
            timestamp="2026-12-01T10:00:00+05:30",
            idempotency_key="u_1",
            db_path=self.sent_db_path,
        )

        # Simulate Monday 2026-12-07 09:00 IST -> completed week is 2026-11-30 .. 2026-12-06
        sim_monday = datetime(2026, 12, 7, 9, 0, tzinfo=REPORT_TZ)
        created_1 = asyncio.run(
            run_weekly_sentiment_report_cycle(
                db_provider=lambda: self.central_db,
                now_dt=sim_monday,
                sentiment_db_path=self.sent_db_path,
                reports_dir=self.reports_dir,
            )
        )
        # Only elder_1 (linked + has weekly sentiment records) gets auto-generated
        self.assertEqual(len(created_1), 1)
        self.assertEqual(created_1[0]["elder_id"], self.elder_1)
        self.assertEqual(list_weekly_reports_for_elder(unlinked_id, db_path=self.sent_db_path), [])

        # Simulate backend restart running scheduler cycle again -> must NOT create duplicates
        created_2 = asyncio.run(
            run_weekly_sentiment_report_cycle(
                db_provider=lambda: self.central_db,
                now_dt=sim_monday,
                sentiment_db_path=self.sent_db_path,
                reports_dir=self.reports_dir,
            )
        )
        self.assertEqual(len(created_2), 0)
        reports_e1 = list_weekly_reports_for_elder(self.elder_1, db_path=self.sent_db_path)
        self.assertEqual(len(reports_e1), 1)
        self.assertTrue(Path(reports_e1[0]["file_path"]).read_bytes().startswith(b"%PDF-"))

    def test_04_caregiver_dashboard_list_download_and_access_control(self):
        # Caregiver 1 lists reports for Elder 1
        res_list = self.client.get(
            f"/api/caregiver/elders/{self.elder_1}/weekly-reports",
            headers={"Authorization": f"Bearer {self.cg_1_token}"},
        )
        self.assertEqual(res_list.status_code, 200, res_list.text)
        reports = res_list.json()["reports"]
        self.assertEqual(len(reports), 1)
        report_id = reports[0]["id"]
        # Ensure private filesystem path is NOT exposed
        self.assertNotIn("file_path", reports[0])

        # Caregiver 1 downloads PDF
        res_dl = self.client.get(
            f"/api/caregiver/elders/{self.elder_1}/weekly-reports/{report_id}/download",
            headers={"Authorization": f"Bearer {self.cg_1_token}"},
        )
        self.assertEqual(res_dl.status_code, 200)
        self.assertEqual(res_dl.headers["content-type"], "application/pdf")
        self.assertTrue(res_dl.content.startswith(b"%PDF-"))

        # Caregiver 2 cannot list, generate, or download Elder 1's reports -> 403
        self.assertEqual(
            self.client.get(
                f"/api/caregiver/elders/{self.elder_1}/weekly-reports",
                headers={"Authorization": f"Bearer {self.cg_2_token}"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f"/api/caregiver/elders/{self.elder_1}/weekly-reports/generate",
                headers={"Authorization": f"Bearer {self.cg_2_token}"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                f"/api/caregiver/elders/{self.elder_1}/weekly-reports/{report_id}/download",
                headers={"Authorization": f"Bearer {self.cg_2_token}"},
            ).status_code,
            403,
        )

        # Caregiver 1 cannot download Elder 1's report under Elder 2's URL or vice-versa
        self.assertEqual(
            self.client.get(
                f"/api/caregiver/elders/{self.elder_2}/weekly-reports/{report_id}/download",
                headers={"Authorization": f"Bearer {self.cg_2_token}"},
            ).status_code,
            404,
        )

        # Dashboard UI includes Weekly Reports section & Download PDF handler
        dash_html = (Path(CURRENT_DIR).parent / "caregiver-dashboard" / "index.html").read_text(encoding="utf-8")
        self.assertIn("weeklyReportsHTML", dash_html)
        self.assertIn("downloadWeeklyReport", dash_html)


if __name__ == "__main__":
    unittest.main()
