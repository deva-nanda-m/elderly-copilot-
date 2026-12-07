"""
Comprehensive Test Suite for Conversation-Driven Health Diary & Dashboard Display.
"""

import asyncio
import os
import secrets
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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
from database.mongodb import CentralDatabase
from database.schemas import CaregiverInDB, ElderInDB
from auth.security import create_caregiver_access_token, hash_password
from health_diary_extractor import process_conversational_health_diary, LOCAL_TZ
from proactive_care import ProactiveCareEngine


class TestHealthDiaryFeature(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.tmp_path = Path(cls._tmp_dir.name)
        cls.db_path = cls.tmp_path / "test_central.db"
        cls.db = CentralDatabase(mongo_uri="", sqlite_path=cls.db_path, auto_backfill=False)
        cls._orig_global_db = mongodb_mod._global_central_db
        cls._orig_backend_global_db = backend_mongodb_mod._global_central_db
        mongodb_mod._global_central_db = cls.db
        backend_mongodb_mod._global_central_db = cls.db

        cls.client = TestClient(app)
        cls.elder_a_id = f"elder_hd_a_{secrets.token_hex(4)}"
        cls.elder_b_id = f"elder_hd_b_{secrets.token_hex(4)}"
        cls.cg_a_id = f"cg_hd_a_{secrets.token_hex(4)}"
        cls.cg_b_id = f"cg_hd_b_{secrets.token_hex(4)}"

        cls.db.save_elder(ElderInDB(
            elder_id=cls.elder_a_id,
            login_identifier="hd_elder_a",
            name="Janaki Amma",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code="CARE-HDA1",
            gender="female",
            age=78,
        ))
        cls.db.save_elder(ElderInDB(
            elder_id=cls.elder_b_id,
            login_identifier="hd_elder_b",
            name="Raghavan Nair",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code="CARE-HDB1",
            gender="male",
            age=81,
        ))
        cls.db.save_caregiver(CaregiverInDB(
            caregiver_id=cls.cg_a_id,
            email="cg.a@test.local",
            name="Caregiver A",
            hashed_password=hash_password("Pass123!"),
        ))
        cls.db.save_caregiver(CaregiverInDB(
            caregiver_id=cls.cg_b_id,
            email="cg.b@test.local",
            name="Caregiver B",
            hashed_password=hash_password("Pass123!"),
        ))
        cls.db.link_caregiver_to_elder(cls.cg_a_id, cls.elder_a_id)
        cls.db.link_caregiver_to_elder(cls.cg_b_id, cls.elder_b_id)

        cls.cg_a_token = create_caregiver_access_token(cls.cg_a_id, "cg.a@test.local", "Caregiver A")
        cls.cg_b_token = create_caregiver_access_token(cls.cg_b_id, "cg.b@test.local", "Caregiver B")

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        mongodb_mod._global_central_db = cls._orig_global_db
        backend_mongodb_mod._global_central_db = cls._orig_backend_global_db
        cls._tmp_dir.cleanup()

    def _extract(self, elder_id: str, msg: str, msg_id: str, history=None):
        return asyncio.run(
            process_conversational_health_diary(
                db=self.db,
                elder_id=elder_id,
                user_msg=msg,
                message_id=msg_id,
                recent_history=history,
                llm_client=None,  # exercises deterministic validated extraction
            )
        )

    def test_01_blood_pressure_extraction_and_validation(self):
        res = self._extract(self.elder_a_id, "My blood pressure this morning was 128/82", "msg_bp_1")
        self.assertEqual(res.saved_status, "created")
        self.assertFalse(res.needs_clarification)
        self.assertEqual(res.validated_fields["bp_systolic"], 128)
        self.assertEqual(res.validated_fields["bp_diastolic"], 82)
        # Missing fields must stay None, never 0
        entries = self.db.get_health_diary_for_date(self.elder_a_id, res.target_date)
        bp_entry = next(e for e in entries if e.id == res.saved_entry_id)
        self.assertIsNone(bp_entry.blood_sugar)
        self.assertIsNone(bp_entry.water_intake_glasses)
        self.assertIsNone(bp_entry.activity_steps)

    def test_02_blood_sugar_entry_with_context(self):
        res = self._extract(self.elder_a_id, "Checked fasting sugar today, it is 114 mg/dL", "msg_sugar_1")
        self.assertEqual(res.saved_status, "created")
        self.assertEqual(res.validated_fields["blood_sugar"], 114.0)
        self.assertEqual(res.validated_fields["blood_sugar_context"], "fasting")

    def test_03_water_intake_entry(self):
        res = self._extract(self.elder_a_id, "I drank 6 glasses of water today", "msg_water_1")
        self.assertEqual(res.saved_status, "created")
        self.assertEqual(res.validated_fields["water_intake_glasses"], 6.0)

    def test_04_sleep_entry_with_proactive_context(self):
        history = [{"role": "model", "text": "സുഖമാണോ? ഇന്നലെ രാത്രി നന്നായി ഉറങ്ങിയോ?"}]
        res = self._extract(self.elder_a_id, "I slept 7.5 hours and had good sleep", "msg_sleep_1", history=history)
        self.assertEqual(res.saved_status, "created")
        self.assertEqual(res.validated_fields["sleep_hours"], 7.5)
        self.assertEqual(res.validated_fields["sleep_quality"], "good")

    def test_05_ambiguous_or_uncertain_information_requests_clarification(self):
        # Single BP number without diastolic -> ambiguous
        res_bp = self._extract(self.elder_a_id, "My BP was 140 today", "msg_ambig_bp")
        self.assertTrue(res_bp.needs_clarification)
        self.assertEqual(res_bp.saved_status, "skipped_uncertain")
        self.assertIsNotNone(res_bp.clarification_prompt)

        # Uncertain phrasing -> not saved
        res_unc = self._extract(self.elder_a_id, "Maybe my sugar was around 150, not sure", "msg_unc_sugar")
        self.assertTrue(res_unc.needs_clarification)
        self.assertEqual(res_unc.saved_status, "skipped_uncertain")

        # Vague sugar without number
        res_vague = self._extract(self.elder_a_id, "My sugar is high today", "msg_vague_sugar")
        self.assertTrue(res_vague.needs_clarification)
        self.assertEqual(res_vague.saved_status, "skipped_uncertain")

    def test_06_duplicate_prevention_and_correction(self):
        # Re-processing same message_id -> duplicate
        res_dup_msg = self._extract(self.elder_a_id, "My blood pressure this morning was 128/82", "msg_bp_1")
        self.assertEqual(res_dup_msg.saved_status, "duplicate")

        # Same reading in a different message on the same date -> duplicate
        res_dup_val = self._extract(self.elder_a_id, "BP is 128/82", "msg_bp_repeat")
        self.assertEqual(res_dup_val.saved_status, "duplicate")

        # Correction updates existing BP reading instead of duplicating
        res_corr = self._extract(self.elder_a_id, "Actually that was wrong, my BP was 122/78", "msg_bp_corr")
        self.assertEqual(res_corr.saved_status, "corrected")
        today_str = datetime.now(LOCAL_TZ).date().isoformat()
        summary = self.db.summarize_daily_health_diary(self.elder_a_id, today_str)
        self.assertEqual(summary["bp_systolic"], 122)
        self.assertEqual(summary["bp_diastolic"], 78)

    def test_07_proactive_engine_checks_missing_diary_fields(self):
        today_str = datetime.now(LOCAL_TZ).date().isoformat()
        missing = self.db.get_missing_daily_diary_fields(self.elder_a_id, today_str)
        # sleep, water_intake, blood_pressure, blood_sugar are already recorded for elder_a today
        self.assertNotIn("sleep", missing)
        self.assertNotIn("water_intake", missing)
        self.assertNotIn("blood_pressure", missing)
        self.assertNotIn("blood_sugar", missing)
        self.assertIn("meals", missing)
        self.assertIn("physical_activity", missing)

        engine = ProactiveCareEngine(db_provider=lambda: self.db)
        # Ensure engine generates an opening without crashing when diary fields exist
        msg = asyncio.run(engine.generate_opening_message(self.elder_a_id, datetime.now(LOCAL_TZ)))
        self.assertTrue(bool(msg.strip()))

    def test_08_caregiver_dashboard_api_and_elder_isolation(self):
        # Caregiver A sees Elder A's health diary summary & records
        res_a = self.client.get(
            f"/api/caregiver/elders/{self.elder_a_id}/health-diary",
            headers={"Authorization": f"Bearer {self.cg_a_token}"},
        )
        self.assertEqual(res_a.status_code, 200, res_a.text)
        body_a = res_a.json()
        self.assertEqual(body_a["elder_id"], self.elder_a_id)
        self.assertEqual(body_a["today_summary"]["bp_systolic"], 122)
        self.assertEqual(body_a["today_summary"]["blood_sugar"], 114.0)
        self.assertEqual(body_a["today_summary"]["water_intake_glasses"], 6.0)
        self.assertEqual(body_a["today_summary"]["sleep_hours"], 7.5)
        self.assertIsNone(body_a["today_summary"]["activity_steps"])

        # Caregiver B (unlinked to Elder A) cannot view Elder A's Health Diary -> 403
        res_forbidden = self.client.get(
            f"/api/caregiver/elders/{self.elder_a_id}/health-diary",
            headers={"Authorization": f"Bearer {self.cg_b_token}"},
        )
        self.assertEqual(res_forbidden.status_code, 403)

        # Caregiver B sees empty/unavailable summary for Elder B (never Elder A's data or 0s)
        res_b = self.client.get(
            f"/api/caregiver/elders/{self.elder_b_id}/health-diary",
            headers={"Authorization": f"Bearer {self.cg_b_token}"},
        )
        self.assertEqual(res_b.status_code, 200)
        self.assertEqual(res_b.json()["count"], 0)
        self.assertIsNone(res_b.json()["today_summary"]["bp_systolic"])

        # Caregiver dashboard HTML serves Health Diary UI section
        dash_html = (Path(CURRENT_DIR).parent / "caregiver-dashboard" / "index.html").read_text(encoding="utf-8")
        self.assertIn("healthDiaryHTML", dash_html)
        self.assertIn("Unavailable", dash_html)


if __name__ == "__main__":
    unittest.main()
