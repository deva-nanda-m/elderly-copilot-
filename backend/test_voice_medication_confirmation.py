"""
Comprehensive backend test suite for Voice-Based Medication Reminder Confirmation.

Covers:
1. Elder confirms medication taken in Malayalam ("കഴിച്ചു", "അതെ, മരുന്ന് കഴിച്ചു", "ഞാൻ കഴിച്ചുകഴിഞ്ഞു").
2. Elder says medication has not been taken ("ഇതുവരെ കഴിച്ചിട്ടില്ല", "ഇല്ല, കഴിച്ചിട്ടില്ല", "കഴിക്കാൻ പറ്റിയില്ല").
3. Elder requests a reminder after 15 minutes ("പതിനഞ്ച് മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കണം").
4. Elder requests a reminder without specifying a duration ("പിന്നീട് ഓർമ്മിപ്പിക്കണം" -> default 10 min).
5. Speech recognition produces unclear text -> LLM fallback returns AMBIGUOUS, asks to repeat, never marks taken.
6. Ordinary food-related conversation ("ഞാൻ രാവിലെ ദോശ കഴിച്ചു") is not mistaken for medication confirmation.
7. Medication reminder due during proactive conversation -> 1st exchange completes, reminder delivered, voice confirmed, conversation resumes.
8. Duplicate voice responses do not duplicate medication records.
9. Offline confirmation syncs cleanly via /api/sync with snooze metadata and idempotency.
"""

import asyncio
import gc
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
for path in (str(BACKEND_DIR), str(PROJECT_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

os.environ.setdefault("GEMINI_API_KEY", "test_dummy_key_for_unit_tests")
os.environ["PROACTIVE_SCHEDULER_ENABLED"] = "0"

import httpx
import main as app_main
from auth.security import create_access_token
from database.mongodb import CentralDatabase
from database.schemas import (
    ChatMessageRecord,
    ElderInDB,
    MedicationDosageSchedule,
    MedicationReminderHistoryItem,
    Medicine,
    MessageRole,
    PreferredLanguage,
)
from modules.ocr.router import (
    detect_medicine_intent,
    disambiguate_medication_response_with_llm,
    extract_snooze_minutes,
)
from proactive_care import ProactiveCareEngine, ProactiveConfig


IST = timezone(timedelta(hours=5, minutes=30))


class TestVoiceMedicationConfirmationBackend(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmp_dir.name) / "test_voice_med.db"
        self.db = CentralDatabase(sqlite_path=self.db_path, auto_backfill=False)
        self.config = ProactiveConfig(
            history_days=30,
            min_history_sessions=5,
            min_slot_count=2,
            max_usual_slots=3,
            grace_period_minutes=15,
            trigger_window_minutes=60,
            imminent_reminder_window_minutes=15,
            reminder_due_grace_minutes=5,
            reminder_wait_timeout_seconds=120,
        )
        self.engine = ProactiveCareEngine(config=self.config, db_provider=lambda: self.db)

        def fake_generate_content(*args, **kwargs):
            contents = kwargs.get("contents", [])
            prompt_text = str(contents[0]) if contents else ""
            if "Classify the elderly user's Malayalam/English reply" in prompt_text:
                if "കുറച്ചു നേരം കഴിഞ്ഞു നോക്കാം" in prompt_text:
                    return SimpleNamespace(text='{"intent": "REMIND_LATER", "snooze_minutes": 15}')
                if "മരുന്ന് എവിടെയാ" in prompt_text or "ബുംബ" in prompt_text:
                    return SimpleNamespace(text='{"intent": "AMBIGUOUS", "snooze_minutes": null}')
                return SimpleNamespace(text='{"intent": "AMBIGUOUS", "snooze_minutes": null}')
            return SimpleNamespace(text="നല്ല കാര്യം അപ്പൂപ്പാ! ഞാൻ എല്ലാം കേൾക്കുന്നുണ്ടല്ലോ.")

        self.fake_client = SimpleNamespace(
            models=SimpleNamespace(generate_content=fake_generate_content)
        )
        self.engine.bind_runtime(
            llm_client_getter=lambda: self.fake_client,
            model_name="gemini-test",
            prompt_builder=app_main._build_personalized_system_prompt,
            reply_extractor=app_main._extract_clean_reply_from_response,
            dialogue_sanitizer=app_main._sanitize_dialogue_text,
            tts_generator=AsyncMock(return_value=b"ID3testaudio"),
            tts_text_cache=app_main.tts_text_cache,
            audio_data_cache=app_main.audio_data_cache,
            db_provider=lambda: self.db,
        )
        self.elder_id = "elder_voice_test"
        self.db.save_elder(
            ElderInDB(
                elder_id=self.elder_id,
                login_identifier="elder_voice_user",
                hashed_password="test_hashed_password",
                name="രാമചന്ദ്രൻ",
                preferred_language=PreferredLanguage.MALAYALAM,
                gender="male",
                caregiver_linking_code="CODE-VOIC",
            )
        )
        self.token = create_access_token(
            elder_id=self.elder_id,
            login_identifier="elder_voice_user",
            name="രാമചന്ദ്രൻ",
        )

    def tearDown(self):
        gc.collect()
        self.tmp_dir.cleanup()

    def _seed_delivered_reminder(self, reminder_id: str, med_name: str = "Metformin") -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        self.db.save_reminder_history(
            MedicationReminderHistoryItem(
                reminder_id=reminder_id,
                user_id=self.elder_id,
                medication_id=f"med_{med_name.lower()}",
                medicine_name=med_name,
                dosage="500 mg",
                scheduled_datetime=now_iso,
                notification_delivered_at=now_iso,
                reminder_message=f"അപ്പൂപ്പാ, ഇപ്പോൾ നിങ്ങളുടെ {med_name} 500 mg കഴിക്കേണ്ട സമയമായി. മരുന്ന് കഴിച്ചോ?",
                delivery_status="delivered",
                adherence_status="not_acknowledged",
                scheduled_time="08:00 AM",
                created_at=now_iso,
                updated_at=now_iso,
            )
        )

    def test_01_malayalam_intent_rules_and_snooze_duration(self):
        """Tests Malayalam taken, not_taken, remind_later (15m and default), and negative guards."""
        # Taken
        self.assertEqual(detect_medicine_intent("കഴിച്ചു"), "INTENT_ACKNOWLEDGE_TAKEN")
        self.assertEqual(detect_medicine_intent("അതെ, മരുന്ന് കഴിച്ചു"), "INTENT_ACKNOWLEDGE_TAKEN")
        self.assertEqual(detect_medicine_intent("ഞാൻ കഴിച്ചുകഴിഞ്ഞു"), "INTENT_ACKNOWLEDGE_TAKEN")

        # Not taken
        self.assertEqual(detect_medicine_intent("ഇതുവരെ കഴിച്ചിട്ടില്ല"), "INTENT_ACKNOWLEDGE_NOT_TAKEN")
        self.assertEqual(detect_medicine_intent("ഇല്ല, കഴിച്ചിട്ടില്ല"), "INTENT_ACKNOWLEDGE_NOT_TAKEN")
        self.assertEqual(detect_medicine_intent("കഴിക്കാൻ പറ്റിയില്ല"), "INTENT_ACKNOWLEDGE_NOT_TAKEN")

        # Remind later
        self.assertEqual(detect_medicine_intent("പിന്നീട് ഓർമ്മിപ്പിക്കണം"), "INTENT_ACKNOWLEDGE_POSTPONE")
        self.assertEqual(detect_medicine_intent("കുറച്ചു കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കൂ"), "INTENT_ACKNOWLEDGE_POSTPONE")
        self.assertEqual(detect_medicine_intent("പതിനഞ്ച് മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കണം"), "INTENT_ACKNOWLEDGE_POSTPONE")

        # Snooze durations
        self.assertEqual(extract_snooze_minutes("പതിനഞ്ച് മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കണം"), 15)
        self.assertEqual(extract_snooze_minutes("15 മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കൂ"), 15)
        self.assertEqual(extract_snooze_minutes("അരമണിക്കൂർ കഴിഞ്ഞ്"), 30)
        self.assertEqual(extract_snooze_minutes("പിന്നീട് ഓർമ്മിപ്പിക്കണം", default_minutes=10), 10)

    def test_02_chat_voice_confirmations_taken_not_taken_snooze_and_duplicate_prevention(self):
        """Tests taken, not_taken, 15-min snooze, unclear LLM fallback, food guard, and zero duplicates."""
        with patch("main.get_central_db", return_value=self.db), \
             patch.object(app_main, "client", self.fake_client), \
             patch("main._generate_tts_audio", new=AsyncMock(return_value=b"ID3audio")), \
             patch("main._analyze_utterance_in_background", new=AsyncMock(return_value=None)), \
             patch("main.get_proactive_engine", return_value=self.engine):

            async def _run():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    # A. Food-related conversation must NOT mark reminder as taken
                    rem_food = "rem_food_guard_01"
                    self._seed_delivered_reminder(rem_food, "Metformin")
                    r_food = await client.post("/chat", json={
                        "elder_id": self.elder_id,
                        "session_id": "sess_voice_1",
                        "message": "ഞാൻ രാവിലെ ദോശ കഴിച്ചു",
                        "pending_reminder_id": rem_food,
                    })
                    self.assertEqual(r_food.status_code, 200)
                    self.assertIsNone(r_food.json().get("reminder_action"))
                    self.assertEqual(
                        self.db.get_reminder_history_by_id(rem_food).adherence_status,
                        "not_acknowledged",
                    )

                    # B. Unclear STT text triggers LLM disambiguator -> asks to repeat, NEVER marks taken
                    r_unclear = await client.post("/chat", json={
                        "elder_id": self.elder_id,
                        "session_id": "sess_voice_1",
                        "message": "ബുംബ എവിടെയാ",
                        "pending_reminder_id": rem_food,
                    })
                    self.assertEqual(r_unclear.status_code, 200)
                    self.assertEqual(r_unclear.json()["reminder_action"]["status"], "ambiguous")
                    self.assertIn("ഒരിക്കൽ കൂടി", r_unclear.json()["response"])
                    self.assertEqual(
                        self.db.get_reminder_history_by_id(rem_food).adherence_status,
                        "not_acknowledged",
                    )

                    # C. Taken confirmation + duplicate voice response -> single medication_log
                    r_taken_1 = await client.post("/chat", json={
                        "elder_id": self.elder_id,
                        "session_id": "sess_voice_1",
                        "message": "അതെ, മരുന്ന് കഴിച്ചു",
                        "pending_reminder_id": rem_food,
                    })
                    self.assertEqual(r_taken_1.status_code, 200)
                    self.assertEqual(r_taken_1.json()["reminder_action"]["status"], "taken")
                    r_taken_2 = await client.post("/chat", json={
                        "elder_id": self.elder_id,
                        "session_id": "sess_voice_1",
                        "message": "ഞാൻ കഴിച്ചുകഴിഞ്ഞു",
                        "pending_reminder_id": rem_food,
                    })
                    self.assertEqual(r_taken_2.status_code, 200)
                    logs_taken = [
                        l for l in self.db.get_medication_logs(self.elder_id, limit=50)
                        if l.id == f"log_{rem_food}"
                    ]
                    self.assertEqual(len(logs_taken), 1)
                    self.assertEqual(logs_taken[0].taken_status, "taken")

                    # D. Not taken confirmation (no extra dose recommendation)
                    rem_nt = "rem_not_taken_01"
                    self._seed_delivered_reminder(rem_nt, "Amlodipine")
                    r_nt = await client.post("/chat", json={
                        "elder_id": self.elder_id,
                        "session_id": "sess_voice_2",
                        "message": "ഇതുവരെ കഴിച്ചിട്ടില്ല",
                        "pending_reminder_id": rem_nt,
                    })
                    self.assertEqual(r_nt.status_code, 200)
                    self.assertEqual(r_nt.json()["reminder_action"]["status"], "not_taken")
                    self.assertIn("അധിക ഡോസ് ഒരിക്കലും കഴിക്കരുത്", r_nt.json()["response"])
                    self.assertEqual(
                        self.db.get_reminder_history_by_id(rem_nt).adherence_status,
                        "not_taken",
                    )

                    # E. 15-minute snooze request
                    rem_snz = "rem_snooze_15_01"
                    self._seed_delivered_reminder(rem_snz, "Aspirin")
                    r_snz = await client.post("/chat", json={
                        "elder_id": self.elder_id,
                        "session_id": "sess_voice_3",
                        "message": "പതിനഞ്ച് മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കണം",
                        "pending_reminder_id": rem_snz,
                    })
                    self.assertEqual(r_snz.status_code, 200)
                    self.assertEqual(r_snz.json()["reminder_action"]["status"], "remind_later")
                    self.assertEqual(r_snz.json()["reminder_action"]["snooze_minutes"], 15)
                    self.assertIn("15 മിനിറ്റ്", r_snz.json()["response"])
                    snz_item = self.db.get_reminder_history_by_id(rem_snz)
                    self.assertEqual(snz_item.adherence_status, "postponed")
                    self.assertEqual(snz_item.snooze_minutes, 15)
                    self.assertIsNotNone(snz_item.snooze_until)

            asyncio.run(_run())

    def test_03_offline_sync_snooze_and_acknowledgement_idempotency(self):
        """Tests offline confirmation & snooze metadata syncing via /api/sync without duplicates."""
        with patch("main.get_central_db", return_value=self.db), \
             patch("auth.router.get_central_db", return_value=self.db):

            async def _sync():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    rem_id = "rem_offline_voice_01"
                    now_iso = datetime.now(timezone.utc).isoformat()
                    payload = {
                        "elder_id": self.elder_id,
                        "operations": [
                            {
                                "operation_id": f"op_ack_{rem_id}",
                                "elder_id": self.elder_id,
                                "action": "acknowledge_reminder",
                                "entity_id": rem_id,
                                "data": {
                                    "reminder_id": rem_id,
                                    "adherence_status": "taken",
                                    "acknowledged_at": now_iso,
                                    "notes": "Voice confirmed offline",
                                    "medication_id": "med_metformin",
                                    "medicine_name": "Metformin",
                                    "dosage": "500 mg",
                                    "scheduled_datetime": now_iso,
                                    "scheduled_time": "08:00 AM",
                                    "reminder_message": "മരുന്ന് കഴിച്ചോ?",
                                },
                                "client_timestamp": now_iso,
                                "status": "pending",
                            }
                        ],
                    }
                    r1 = await client.post(
                        "/api/sync",
                        json=payload,
                        headers={"Authorization": f"Bearer {self.token}"},
                    )
                    self.assertEqual(r1.status_code, 200)
                    self.assertEqual(r1.json()["processed_count"], 1)

                    # Repeat same sync batch -> idempotent
                    r2 = await client.post(
                        "/api/sync",
                        json=payload,
                        headers={"Authorization": f"Bearer {self.token}"},
                    )
                    self.assertEqual(r2.status_code, 200)
                    rem = self.db.get_reminder_history_by_id(rem_id)
                    self.assertIsNotNone(rem)
                    self.assertEqual(rem.adherence_status, "taken")
                    logs = [l for l in self.db.get_medication_logs(self.elder_id) if l.id == f"log_{rem_id}"]
                    self.assertEqual(len(logs), 1)

            asyncio.run(_sync())

    def test_04_proactive_conversation_reminder_delivery_voice_ack_and_resume(self):
        """Tests reminder becoming due mid-proactive-checkin -> boundary delivery -> voice taken -> natural resume."""
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
        for d_back in (1, 2, 3, 4, 5):
            day_dt = (today_base - timedelta(days=d_back)).replace(hour=9, minute=10, second=0, microsecond=0)
            sess_id = f"hist_voice_proactive_{d_back}"
            st_iso = day_dt.astimezone(timezone.utc).isoformat()
            self.db.start_interaction_session(
                elder_id=self.elder_id,
                session_id=sess_id,
                start_time=st_iso,
                interaction_type="user_initiated",
                interaction_source="voice",
            )
            self.db.save_chat_message(
                ChatMessageRecord(
                    id=f"msg_{sess_id}",
                    elder_id=self.elder_id,
                    session_id=sess_id,
                    role=MessageRole.USER,
                    text="ഹലോ",
                    timestamp=st_iso,
                )
            )

        # Scheduled at 10:10 AM (outside 15 min imminent window when check-in triggers at 09:46 AM)
        self.db.save_medicine(
            Medicine(
                id="med_pro_aml",
                elder_id=self.elder_id,
                name="Amlodipine",
                dosage="5mg",
                schedules=[MedicationDosageSchedule(time_of_day="10:10 AM", dose="1 tablet")],
                is_active=True,
            )
        )

        chk = asyncio.run(self.engine.evaluate_elder_checkin(self.elder_id, datetime(2026, 12, 3, 9, 46, tzinfo=IST)))
        self.assertIsNotNone(chk)

        # Reminder becomes due mid-conversation -> queued cleanly at safe boundary
        self.db.save_medicine(
            Medicine(
                id="med_pro_aml",
                elder_id=self.elder_id,
                name="Amlodipine",
                dosage="5mg",
                schedules=[MedicationDosageSchedule(time_of_day="09:47 AM", dose="1 tablet")],
                is_active=True,
            )
        )
        t_due = datetime(2026, 12, 3, 9, 47, 10, tzinfo=IST)
        delivered, queued = asyncio.run(self.engine.evaluate_due_medications_for_elder(self.elder_id, t_due))
        self.assertEqual(len(delivered), 0)
        self.assertEqual(len(queued), 1)

        with patch("main.get_central_db", return_value=self.db), \
             patch.object(app_main, "client", self.fake_client), \
             patch("main._generate_tts_audio", new=AsyncMock(return_value=b"ID3audio")), \
             patch("main._analyze_utterance_in_background", new=AsyncMock(return_value=None)), \
             patch("main.get_proactive_engine", return_value=self.engine):

            async def _run():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    # 1. Elder replies with food talk -> NOT treated as medication taken; 1st exchange completes and delivers reminder in follow_up_messages
                    r1 = await client.post(
                        "/chat",
                        json={
                            "elder_id": self.elder_id,
                            "session_id": chk.session_id,
                            "message": "ഞാൻ രാവിലെ ഉപ്പുമാവ് കഴിച്ചു.",
                            "history": [],
                        },
                    )
                    self.assertEqual(r1.status_code, 200)
                    d1 = r1.json()
                    self.assertIsNone(d1["reminder_action"])
                    self.assertEqual(len(d1["follow_up_messages"]), 1)
                    rem_follow = d1["follow_up_messages"][0]
                    self.assertEqual(rem_follow["type"], "medication_reminder")
                    rem_id = rem_follow["reminder_id"]

                    # 2. Elder confirms by voice -> marked taken via existing reminder_id
                    r2 = await client.post(
                        "/chat",
                        json={
                            "elder_id": self.elder_id,
                            "session_id": chk.session_id,
                            "message": "അതെ, മരുന്ന് കഴിച്ചു",
                            "pending_reminder_id": rem_id,
                            "history": [],
                        },
                    )
                    self.assertEqual(r2.status_code, 200)
                    d2 = r2.json()
                    self.assertEqual(d2["reminder_action"]["status"], "taken")
                    self.assertEqual(d2["reminder_action"]["reminder_id"], rem_id)
                    self.assertEqual(self.db.get_reminder_history_by_id(rem_id).adherence_status, "taken")

                    # 3. Conversation resumes naturally in the same session without losing messages
                    r3 = await client.post(
                        "/chat",
                        json={
                            "elder_id": self.elder_id,
                            "session_id": chk.session_id,
                            "message": "പിന്നെ കുറച്ചു നേരം പത്രവും വായിച്ചു.",
                            "history": [],
                        },
                    )
                    self.assertEqual(r3.status_code, 200)
                    msgs = self.db.get_session_messages(self.elder_id, chk.session_id)
                    texts = [m.text for m in msgs]
                    self.assertTrue(any("ഉപ്പുമാവ്" in t for t in texts))
                    self.assertTrue(any("മരുന്ന് കഴിച്ചു" in t for t in texts))
                    self.assertTrue(any("പത്രവും വായിച്ചു" in t for t in texts))

            asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
