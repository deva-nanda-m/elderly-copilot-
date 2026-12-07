"""
Comprehensive test suite for Personalized Proactive Check-ins & Medication Reminder Priority.

Covers all 12 required scenarios:
1. Elder interacts during usual period -> no proactive check-in.
2. Elder misses usual period -> one Malayalam check-in is initiated (with varied openings & per-elder patterns).
3. Elder responds -> bot generates a meaningful contextual response.
4. Elder does not respond -> no repeated check-in.
5. Ordinary conversation is already active -> no proactive interruption.
6. Medication reminder is approaching -> reminder priority suppresses check-in.
7. Reminder becomes due during proactive exchange -> 1 exchange completes, then reminder is delivered (plus no indefinite wait).
8. Conversation continues after reminder without losing context.
9. Scheduler executes multiple times / concurrently -> no duplicate proactive messages.
10. Flutter chat screen closed -> backend initiates & delivers via existing DB + polling endpoint.
11. Insufficient history (even with system-initiated sessions) -> no fabricated personalized schedule; optional fallback only.
12. Quiet hours and daily check-in limits are respected.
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
    Medicine,
    MessageRole,
    PreferredLanguage,
)
from proactive_care import ProactiveCareEngine, ProactiveConfig


IST = timezone(timedelta(hours=5, minutes=30))


class TestProactiveCheckins(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmp_dir.name) / "test_proactive.db"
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
            quiet_hours_start="22:00",
            quiet_hours_end="07:00",
            max_checkins_per_day=2,
            cooldown_minutes=180,
            pattern_refresh_hours=24,
            pattern_min_new_sessions=3,
        )
        self.engine = ProactiveCareEngine(config=self.config, db_provider=lambda: self.db)
        self.captured_prompts = []

        def fake_generate_content(*args, **kwargs):
            contents = kwargs.get("contents", [])
            self.captured_prompts.append(contents)
            prompt_text = ""
            if contents:
                first = contents[0]
                if isinstance(first, str):
                    prompt_text = first
                elif hasattr(first, "parts") and first.parts:
                    prompt_text = " ".join(getattr(p, "text", "") or "" for p in first.parts)

            if "initiating a gentle, friendly proactive check-in" in prompt_text:
                return SimpleNamespace(text="സുഖമാണോ അപ്പൂപ്പാ? ഇന്ന് എന്തൊക്കെയാണ് വിശേഷങ്ങൾ?")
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
            tts_generator=AsyncMock(return_value=b"ID3proactivetest"),
            tts_text_cache=app_main.tts_text_cache,
            audio_data_cache=app_main.audio_data_cache,
            db_provider=lambda: self.db,
        )

    def tearDown(self):
        gc.collect()
        self.tmp_dir.cleanup()

    def _create_elder(self, elder_id: str, gender: str = "male") -> None:
        self.db.save_elder(
            ElderInDB(
                elder_id=elder_id,
                login_identifier=f"user_{elder_id}",
                hashed_password="test_hashed_password",
                name="Test Elder",
                preferred_language=PreferredLanguage.MALAYALAM,
                gender=gender,
                caregiver_linking_code=f"CODE-{elder_id[-4:].upper()}",
            )
        )

    def _seed_user_sessions(
        self,
        elder_id: str,
        local_hour: int,
        local_minute: int,
        days_back_list: list[int],
        base_local_date: datetime,
        interaction_type: str = "user_initiated",
        interaction_source: str = "voice",
    ) -> None:
        for idx, d_back in enumerate(days_back_list):
            day_dt = (base_local_date - timedelta(days=d_back)).replace(
                hour=local_hour, minute=local_minute, second=0, microsecond=0
            )
            sess_id = f"hist_{elder_id}_{interaction_type}_{d_back}_{local_hour}{local_minute}_{idx}"
            st_iso = day_dt.astimezone(timezone.utc).isoformat()
            self.db.start_interaction_session(
                elder_id=elder_id,
                session_id=sess_id,
                start_time=st_iso,
                interaction_type=interaction_type,
                interaction_source=interaction_source,
            )
            self.db.save_chat_message(
                ChatMessageRecord(
                    id=f"m_u_{sess_id}",
                    elder_id=elder_id,
                    session_id=sess_id,
                    role=MessageRole.USER,
                    text="ഹലോ",
                    timestamp=st_iso,
                    metadata={"interaction_type": interaction_type, "interaction_source": interaction_source},
                )
            )
            self.db.end_interaction_session(
                elder_id=elder_id,
                session_id=sess_id,
                end_time=(day_dt + timedelta(minutes=3)).astimezone(timezone.utc).isoformat(),
                status="completed",
            )

    def test_01_elder_interacts_during_usual_period_no_checkin(self):
        """1. Elder interacts during their usual period -> no proactive check-in."""
        elder_id = "elder_t01"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
        # Seed 6 user-initiated sessions around 09:10 over past 6 days
        self._seed_user_sessions(elder_id, 9, 10, [1, 2, 3, 4, 5, 6], today_base)
        # Elder interacts today at 09:15 (inside 09:00-09:30 slot)
        self._seed_user_sessions(elder_id, 9, 15, [0], today_base)

        check_time = datetime(2026, 12, 3, 9, 50, tzinfo=IST)
        res = asyncio.run(self.engine.evaluate_elder_checkin(elder_id, check_time))
        self.assertIsNone(res)
        self.assertEqual(len(self.db.get_care_checkins(elder_id)), 0)

    def test_02_elder_misses_usual_period_one_malayalam_checkin_and_per_elder_learning(self):
        """2. Elder misses usual period -> wait grace period, then 1 Malayalam check-in; per-elder learning & no repeat openings."""
        elder_a = "elder_a02"
        elder_b = "elder_b02"
        self._create_elder(elder_a, gender="male")
        self._create_elder(elder_b, gender="female")
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)

        # Elder A chats around 09:05; Elder B chats around 16:10 (different schedules!)
        self._seed_user_sessions(elder_a, 9, 5, [1, 2, 3, 4, 5], today_base)
        self._seed_user_sessions(elder_b, 16, 10, [1, 2, 3, 4, 5], today_base)

        # Also seed system_initiated sessions for Elder A at 13:00 — MUST be excluded from learning
        self._seed_user_sessions(
            elder_a, 13, 0, [1, 2, 3, 4, 5, 6], today_base,
            interaction_type="system_initiated", interaction_source="proactive_checkin",
        )

        pat_a = self.engine.get_elder_pattern(elder_a, today_base)
        pat_b = self.engine.get_elder_pattern(elder_b, today_base)
        self.assertEqual(pat_a.usual_slots, [18])  # 09:00-09:30
        self.assertNotIn(26, pat_a.slot_counts)    # 13:00 system sessions excluded
        self.assertEqual(pat_b.usual_slots, [32])  # 16:00-16:30

        # Inside grace period (09:35 < 09:30 + 15m) -> should wait, no check-in yet
        during_grace = datetime(2026, 12, 3, 9, 35, tzinfo=IST)
        self.assertIsNone(asyncio.run(self.engine.evaluate_elder_checkin(elder_a, during_grace)))

        # After grace period (09:46 >= 09:45) -> initiates 1 Malayalam check-in for Elder A, none for Elder B
        after_grace = datetime(2026, 12, 3, 9, 46, tzinfo=IST)
        chk_a = asyncio.run(self.engine.evaluate_elder_checkin(elder_a, after_grace))
        chk_b = asyncio.run(self.engine.evaluate_elder_checkin(elder_b, after_grace))
        self.assertIsNotNone(chk_a)
        self.assertIsNone(chk_b)
        self.assertEqual(chk_a.status, "awaiting_response")
        self.assertTrue(any("\u0d00" <= ch <= "\u0d7f" for ch in chk_a.prompt_text))
        self.assertTrue(chk_a.audio_url.startswith("/api/tts/stream/"))

        # Verify session and chat_message were created in DB
        sess = self.db.get_interaction_session(elder_a, chk_a.session_id)
        self.assertIsNotNone(sess)
        self.assertEqual(sess.interaction_type, "system_initiated")
        self.assertEqual(sess.interaction_source, "proactive_checkin")
        msgs = self.db.get_session_messages(elder_a, chk_a.session_id)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0].role, MessageRole.ASSISTANT)
        self.assertEqual(msgs[0].text, chk_a.prompt_text)

        # Verify fallback avoids repeating the same opening on a subsequent day
        self.db.update_care_checkin(chk_a.id, status="completed", elder_response="സുഖമാണ്")
        next_day_after_grace = datetime(2026, 12, 4, 9, 46, tzinfo=IST)
        chk_a_day2 = asyncio.run(self.engine.evaluate_elder_checkin(elder_a, next_day_after_grace))
        self.assertIsNotNone(chk_a_day2)
        self.assertNotEqual(chk_a_day2.prompt_text, chk_a.prompt_text)

    def test_03_elder_responds_bot_generates_meaningful_reply(self):
        """3. Elder responds to check-in -> bot generates contextual reply and completes check-in."""
        elder_id = "elder_t03"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
        self._seed_user_sessions(elder_id, 9, 10, [1, 2, 3, 4, 5], today_base)

        chk = asyncio.run(self.engine.evaluate_elder_checkin(elder_id, datetime(2026, 12, 3, 9, 46, tzinfo=IST)))
        self.assertIsNotNone(chk)

        with patch("main.get_central_db", return_value=self.db), \
             patch.object(app_main, "client", self.fake_client), \
             patch("main._generate_tts_audio", new=AsyncMock(return_value=b"ID3audio")), \
             patch("main._analyze_utterance_in_background", new=AsyncMock(return_value=None)), \
             patch("main.get_proactive_engine", return_value=self.engine):

            async def _reply():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    return await client.post(
                        "/chat",
                        json={
                            "elder_id": elder_id,
                            "session_id": chk.session_id,
                            "message": "സുഖമാണ്, ഞാൻ ചായ കുടിക്കുകയായിരുന്നു.",
                            "history": [],
                        },
                    )

            resp = asyncio.run(_reply())
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(len(body["response"]) > 0)

        # Verify LLM received the proactive opening in its conversation history
        chat_prompt_call = self.captured_prompts[-1]
        texts_passed = [
            " ".join(getattr(p, "text", "") or "" for p in getattr(c, "parts", []))
            for c in chat_prompt_call
        ]
        self.assertTrue(any(chk.prompt_text in t for t in texts_passed))

        updated_chk = self.db.get_care_checkins(elder_id)[0]
        self.assertEqual(updated_chk.status, "completed")
        self.assertIn("ചായ", updated_chk.elder_response)

    def test_04_elder_does_not_respond_no_repeated_checkin(self):
        """4. Elder does not respond -> no repeated check-in even later in the day."""
        elder_id = "elder_t04"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
        # Two usual slots: 09:00 and 15:00
        self._seed_user_sessions(elder_id, 9, 5, [1, 2, 3, 4, 5], today_base)
        self._seed_user_sessions(elder_id, 15, 5, [1, 2, 3, 4, 5], today_base)

        first = asyncio.run(self.engine.evaluate_elder_checkin(elder_id, datetime(2026, 12, 3, 9, 46, tzinfo=IST)))
        self.assertIsNotNone(first)
        self.assertEqual(first.status, "awaiting_response")

        # 6 hours later (past cooldown), second slot 15:00 is missed too — MUST NOT send another check-in!
        second = asyncio.run(self.engine.evaluate_elder_checkin(elder_id, datetime(2026, 12, 3, 15, 46, tzinfo=IST)))
        self.assertIsNone(second)
        self.assertEqual(len(self.db.get_care_checkins(elder_id)), 1)

    def test_05_ordinary_conversation_active_no_interruption(self):
        """5. Ordinary conversation already active -> no proactive interruption."""
        elder_id = "elder_t05"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
        self._seed_user_sessions(elder_id, 9, 10, [1, 2, 3, 4, 5], today_base)

        # Elder started an ordinary active session at 08:50 and spoke again at 09:42
        now_t = datetime(2026, 12, 3, 9, 46, tzinfo=IST)
        self.db.start_interaction_session(
            elder_id=elder_id,
            session_id="ordinary_active_sess",
            start_time=(now_t - timedelta(minutes=56)).astimezone(timezone.utc).isoformat(),
            interaction_type="user_initiated",
            interaction_source="voice",
        )
        # Simulate update at 09:42 (recent active)
        self.db.save_chat_message(
            ChatMessageRecord(
                id="ord_msg_1",
                elder_id=elder_id,
                session_id="ordinary_active_sess",
                role=MessageRole.USER,
                text="പത്രം വായിക്കുകയായിരുന്നു",
                timestamp=(now_t - timedelta(minutes=4)).astimezone(timezone.utc).isoformat(),
            )
        )

        chk = asyncio.run(self.engine.evaluate_elder_checkin(elder_id, now_t))
        self.assertIsNone(chk)
        self.assertEqual(len(self.db.get_care_checkins(elder_id)), 0)

    def test_06_medication_reminder_approaching_priority_respected(self):
        """6. Medication reminder approaching within imminent window -> proactive check-in suppressed."""
        elder_id = "elder_t06"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
        self._seed_user_sessions(elder_id, 9, 10, [1, 2, 3, 4, 5], today_base)

        # Medication scheduled at 09:55 (within 15 min of 09:46 check-in time)
        self.db.save_medicine(
            Medicine(
                id="med_t06",
                elder_id=elder_id,
                name="Metformin",
                dosage="500mg",
                schedules=[MedicationDosageSchedule(time_of_day="09:55 AM", dose="1 tablet")],
                is_active=True,
            )
        )

        chk = asyncio.run(self.engine.evaluate_elder_checkin(elder_id, datetime(2026, 12, 3, 9, 46, tzinfo=IST)))
        self.assertIsNone(chk)

    def test_07_and_08_reminder_during_proactive_exchange_and_context_continuation(self):
        """
        7. Reminder becomes due during proactive exchange -> 1 exchange completes, then reminder delivered.
        8. Conversation continues after reminder without losing context.
        Also verifies timeout prevents indefinite delay when elder doesn't reply.
        """
        elder_id = "elder_t07"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
        self._seed_user_sessions(elder_id, 9, 10, [1, 2, 3, 4, 5], today_base)

        # Schedule medicine at 10:10 (not imminent at 09:46 because 24 min away > 15 min window)
        self.db.save_medicine(
            Medicine(
                id="med_t07",
                elder_id=elder_id,
                name="Amlodipine",
                dosage="5mg",
                schedules=[MedicationDosageSchedule(time_of_day="10:10 AM", dose="1 tablet")],
                is_active=True,
            )
        )

        # Step 1: Proactive check-in starts at 09:46
        chk = asyncio.run(self.engine.evaluate_elder_checkin(elder_id, datetime(2026, 12, 3, 9, 46, tzinfo=IST)))
        self.assertIsNotNone(chk)

        # Step 2: Simulate medication becoming due while waiting for elder's 1st reply (within wait timeout)
        # Re-seed medicine at 09:47 and evaluate due meds at 09:47:10 (70s after check-in < 120s timeout)
        self.db.save_medicine(
            Medicine(
                id="med_t07",
                elder_id=elder_id,
                name="Amlodipine",
                dosage="5mg",
                schedules=[MedicationDosageSchedule(time_of_day="09:47 AM", dose="1 tablet")],
                is_active=True,
            )
        )
        t_due = datetime(2026, 12, 3, 9, 47, 10, tzinfo=IST)
        delivered, queued = asyncio.run(self.engine.evaluate_due_medications_for_elder(elder_id, t_due))
        self.assertEqual(len(delivered), 0)
        self.assertEqual(len(queued), 1)

        # Step 3: Elder responds via /chat -> completes 1 exchange AND delivers medication reminder next
        with patch("main.get_central_db", return_value=self.db), \
             patch.object(app_main, "client", self.fake_client), \
             patch("main._generate_tts_audio", new=AsyncMock(return_value=b"ID3audio")), \
             patch("main._analyze_utterance_in_background", new=AsyncMock(return_value=None)), \
             patch("main.get_proactive_engine", return_value=self.engine):

            async def _exchange_and_continue():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    r1 = await client.post(
                        "/chat",
                        json={
                            "elder_id": elder_id,
                            "session_id": chk.session_id,
                            "message": "ഞാൻ രാവിലെ ഉപ്പുമാവ് കഴിച്ചു.",
                            "history": [],
                        },
                    )
                    self.assertEqual(r1.status_code, 200)
                    d1 = r1.json()
                    self.assertEqual(len(d1["follow_up_messages"]), 1)
                    rem_follow = d1["follow_up_messages"][0]
                    self.assertEqual(rem_follow["type"], "medication_reminder")
                    self.assertIn("Amlodipine", rem_follow["text"])

                    # Step 4 (Test #8): Elder continues conversation after reminder without losing context
                    r2 = await client.post(
                        "/chat",
                        json={
                            "elder_id": elder_id,
                            "session_id": chk.session_id,
                            "message": "പിന്നെ കുറച്ചു നേരം പത്രവും വായിച്ചു.",
                            "history": [],
                        },
                    )
                    self.assertEqual(r2.status_code, 200)
                    return d1, r2.json()

            asyncio.run(_exchange_and_continue())

        # Verify chronological messages in the same session:
        # 1. Proactive opening -> 2. Elder reply ("ഉപ്പുമാവ്") -> 3. Bot reply -> 4. Med reminder -> 5. Elder continuation -> 6. Bot reply
        sess_msgs = self.db.get_session_messages(elder_id, chk.session_id)
        self.assertEqual(len(sess_msgs), 6)
        self.assertEqual(sess_msgs[0].role, MessageRole.ASSISTANT)
        self.assertIn("ഉപ്പുമാവ്", sess_msgs[1].text)
        self.assertEqual(sess_msgs[2].role, MessageRole.ASSISTANT)
        self.assertIn("Amlodipine", sess_msgs[3].text)
        self.assertIn("പത്രവും", sess_msgs[4].text)
        self.assertEqual(sess_msgs[5].role, MessageRole.ASSISTANT)

        # Verify LLM context on continuation turn still included the pre-reminder topic ("ഉപ്പുമാവ്")
        last_prompt_call = self.captured_prompts[-1]
        last_texts = [
            " ".join(getattr(p, "text", "") or "" for p in getattr(c, "parts", []))
            for c in last_prompt_call
        ]
        self.assertTrue(any("ഉപ്പുമാവ്" in t for t in last_texts))

        # Verify timeout safety: if elder never responds to a check-in and reminder is due past wait timeout
        elder_timeout = "elder_t07_timeout"
        self._create_elder(elder_timeout)
        self._seed_user_sessions(elder_timeout, 9, 10, [1, 2, 3, 4, 5], today_base)
        chk2 = asyncio.run(self.engine.evaluate_elder_checkin(elder_timeout, datetime(2026, 12, 3, 9, 46, tzinfo=IST)))
        self.assertIsNotNone(chk2)
        self.db.save_medicine(
            Medicine(
                id="med_t07_to",
                elder_id=elder_timeout,
                name="Metformin",
                dosage="500mg",
                schedules=[MedicationDosageSchedule(time_of_day="09:49 AM", dose="1 tablet")],
                is_active=True,
            )
        )
        # At 09:49:30 (>120s since 09:46 check-in), reminder MUST deliver immediately without waiting forever!
        deliv_to, queued_to = asyncio.run(
            self.engine.evaluate_due_medications_for_elder(elder_timeout, datetime(2026, 12, 3, 9, 49, 30, tzinfo=IST))
        )
        self.assertEqual(len(deliv_to), 1)
        self.assertEqual(len(queued_to), 0)

    def test_09_scheduler_multiple_executions_no_duplicates(self):
        """9. Scheduler executes multiple times (including concurrently) -> zero duplicates."""
        elder_id = "elder_t09"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
        self._seed_user_sessions(elder_id, 9, 10, [1, 2, 3, 4, 5], today_base)

        run_at = datetime(2026, 12, 3, 9, 46, tzinfo=IST)

        async def _parallel_ticks():
            return await asyncio.gather(
                self.engine.run_cycle(run_at),
                self.engine.run_cycle(run_at),
                self.engine.run_cycle(run_at),
            )

        results = asyncio.run(_parallel_ticks())
        total_initiated = sum(len(r.checkins_initiated) for r in results)
        self.assertEqual(total_initiated, 1)
        self.assertEqual(len(self.db.get_care_checkins(elder_id)), 1)

    def test_10_flutter_chat_screen_closed_backend_initiates_and_delivers(self):
        """10. Flutter chat screen is closed -> backend initiates check-in and delivers via pending endpoint."""
        elder_id = "elder_t10"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
        self._seed_user_sessions(elder_id, 9, 10, [1, 2, 3, 4, 5], today_base)

        run_at = datetime(2026, 12, 3, 9, 46, tzinfo=IST)
        eval_res = asyncio.run(self.engine.run_cycle(run_at))
        self.assertEqual(len(eval_res.checkins_initiated), 1)
        chk_id = eval_res.checkins_initiated[0]["id"]

        with patch("proactive_care.get_proactive_engine", return_value=self.engine):
            async def _poll_and_ack():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    r_pend = await client.get(f"/api/proactive/pending/{elder_id}")
                    self.assertEqual(r_pend.status_code, 200)
                    data = r_pend.json()
                    self.assertEqual(len(data["checkins"]), 1)
                    self.assertEqual(data["checkins"][0]["id"], chk_id)

                    r_ack = await client.post(f"/api/proactive/{chk_id}/delivered")
                    self.assertEqual(r_ack.status_code, 200)

                    r_pend2 = await client.get(f"/api/proactive/pending/{elder_id}")
                    self.assertEqual(len(r_pend2.json()["checkins"]), 0)

            asyncio.run(_poll_and_ack())

    def test_11_insufficient_history_no_fabricated_schedule_with_optional_fallback(self):
        """11. Elder has insufficient history -> no fabricated schedule; optional caregiver scheduled check-in fallback works."""
        elder_id = "elder_t11"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 9, 0, tzinfo=IST)

        # Only 2 user-initiated sessions (< min 5), even with 8 system-initiated sessions
        self._seed_user_sessions(elder_id, 9, 10, [1, 2], today_base)
        self._seed_user_sessions(
            elder_id, 9, 10, [3, 4, 5, 6, 7, 8, 9, 10], today_base,
            interaction_type="system_initiated", interaction_source="proactive_checkin",
        )

        pat = self.engine.get_elder_pattern(elder_id, today_base)
        self.assertTrue(pat.insufficient_history)
        self.assertEqual(pat.usual_slots, [])
        self.assertIsNone(asyncio.run(self.engine.evaluate_elder_checkin(elder_id, datetime(2026, 12, 3, 9, 46, tzinfo=IST))))

        # Now add a caregiver-scheduled Wellness check-in fallback at 11:00
        self.db.save_reminder(elder_id=elder_id, title="Morning Wellness", time="11:00", type="Wellness")
        pat_fb = self.engine.get_elder_pattern(elder_id, today_base, force_refresh=True)
        self.assertTrue(pat_fb.insufficient_history)
        self.assertEqual(pat_fb.fallback_times, [(11, 0)])

        fb_chk = asyncio.run(self.engine.evaluate_elder_checkin(elder_id, datetime(2026, 12, 3, 11, 20, tzinfo=IST)))
        self.assertIsNotNone(fb_chk)
        self.assertEqual(fb_chk.checkin_type, "routine")

    def test_12_quiet_hours_and_daily_limit_respected(self):
        """12. Quiet hours and daily check-in limits are respected."""
        elder_id = "elder_t12"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 3, 22, 0, tzinfo=IST)

        # Quiet hours test: usual slot at 22:00 (inside 22:00-07:00 quiet hours)
        self._seed_user_sessions(elder_id, 22, 5, [1, 2, 3, 4, 5], today_base)
        quiet_chk = asyncio.run(self.engine.evaluate_elder_checkin(elder_id, datetime(2026, 12, 3, 22, 46, tzinfo=IST)))
        self.assertIsNone(quiet_chk)

        # Daily limit test: 3 daytime usual slots (08:00, 13:00, 18:00), max_checkins_per_day = 2
        elder_lim = "elder_t12_lim"
        self._create_elder(elder_lim)
        self._seed_user_sessions(elder_lim, 8, 5, [1, 2, 3, 4, 5], today_base)
        self._seed_user_sessions(elder_lim, 13, 5, [1, 2, 3, 4, 5], today_base)
        self._seed_user_sessions(elder_lim, 18, 5, [1, 2, 3, 4, 5], today_base)

        c1 = asyncio.run(self.engine.evaluate_elder_checkin(elder_lim, datetime(2026, 12, 3, 8, 46, tzinfo=IST)))
        self.assertIsNotNone(c1)
        self.db.update_care_checkin(c1.id, status="completed", elder_response="ഉവ്വ്")

        c2 = asyncio.run(self.engine.evaluate_elder_checkin(elder_lim, datetime(2026, 12, 3, 13, 46, tzinfo=IST)))
        self.assertIsNotNone(c2)
        self.db.update_care_checkin(c2.id, status="completed", elder_response="ശരി")

        # 3rd check-in same day (>4h later, past cooldown) MUST be blocked by daily limit
        c3 = asyncio.run(self.engine.evaluate_elder_checkin(elder_lim, datetime(2026, 12, 3, 18, 46, tzinfo=IST)))
        self.assertIsNone(c3)
        self.assertEqual(len(self.db.get_care_checkins(elder_lim)), 2)

    def test_13_back_to_back_normal_conversations_with_history_and_food_guard(self):
        """13. Back-to-back normal /chat turns with non-empty history succeed and food talk is not hijacked."""
        elder_id = "elder_t13_b2b"
        self._create_elder(elder_id)

        from database.schemas import MedicationReminderHistoryItem
        stale_dt = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        self.db.save_reminder_history(
            MedicationReminderHistoryItem(
                reminder_id=f"rem_{elder_id}_stale",
                user_id=elder_id,
                medication_id="med_fixture_01",
                medicine_name="TestMed",
                dosage="10 mg",
                scheduled_datetime=stale_dt,
                notification_delivered_at=stale_dt,
                reminder_message="മരുന്ന് കഴിക്കാൻ സമയമായി.",
                delivery_status="delivered",
                adherence_status="not_acknowledged",
                created_at=stale_dt,
                updated_at=stale_dt,
            )
        )

        with patch("main.get_central_db", return_value=self.db), \
             patch.object(app_main, "client", self.fake_client), \
             patch("main._generate_tts_audio", new=AsyncMock(return_value=b"ID3audio")), \
             patch("main._analyze_utterance_in_background", new=AsyncMock(return_value=None)), \
             patch("main.get_proactive_engine", return_value=self.engine):

            async def _run_turns():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    r1 = await client.post(
                        "/chat",
                        json={
                            "elder_id": elder_id,
                            "session_id": "b2b_normal_sess",
                            "message": "ഹലോ എന്നോട് കുറച്ച് സംസാരിക്കാമോ",
                            "history": [],
                            "interaction_source": "voice",
                        },
                    )
                    self.assertEqual(r1.status_code, 200)
                    d1 = r1.json()

                    r2 = await client.post(
                        "/chat",
                        json={
                            "elder_id": elder_id,
                            "session_id": "b2b_normal_sess",
                            "message": "ഞാൻ രാവിലെ ദോശ കഴിച്ചു",
                            "history": [
                                {"role": "user", "text": "ഹലോ എന്നോട് കുറച്ച് സംസാരിക്കാമോ"},
                                {"role": "model", "text": d1["response"]},
                            ],
                            "interaction_source": "voice",
                        },
                    )
                    self.assertEqual(r2.status_code, 200)
                    d2 = r2.json()

                    r3 = await client.post(
                        "/chat",
                        json={
                            "elder_id": elder_id,
                            "session_id": "b2b_normal_sess",
                            "message": "നിനക്ക് കഥ പറയാനറിയാമോ",
                            "history": [
                                {"role": "user", "text": "ഹലോ എന്നോട് കുറച്ച് സംസാരിക്കാമോ"},
                                {"role": "model", "text": d1["response"]},
                                {"role": "user", "text": "ഞാൻ രാവിലെ ദോശ കഴിച്ചു"},
                                {"role": "model", "text": d2["response"]},
                            ],
                            "interaction_source": "voice",
                        },
                    )
                    self.assertEqual(r3.status_code, 200)
                    return d1, d2, r3.json()

            _, d2, _ = asyncio.run(_run_turns())
            self.assertNotIn("കുറിച്ചു വെച്ചിട്ടുണ്ട്", d2["response"])
            self.assertNotIn(elder_id, self.engine._in_flight_turns)
            rem = self.db.get_reminder_history_by_id(f"rem_{elder_id}_stale")
            self.assertEqual(rem.adherence_status, "not_acknowledged")
            msgs = self.db.get_session_messages(elder_id, "b2b_normal_sess")
            self.assertEqual(len(msgs), 6)

    def test_14_dev_testing_support_all_conditions_and_delivery(self):
        """14. Dev-only endpoints exercise the real engine across all 9 conditions, delivery, persistence, and dedup."""
        elder_id = "elder_t14_dev"
        self._create_elder(elder_id)
        today_base = datetime(2026, 12, 4, 9, 0, tzinfo=IST)
        # Seed usual slot at 09:00-09:30 and 15:00-15:30 and 19:00-19:30
        self._seed_user_sessions(elder_id, 9, 10, [1, 2, 3, 4, 5], today_base)
        self._seed_user_sessions(elder_id, 15, 10, [1, 2, 3, 4, 5], today_base)
        self._seed_user_sessions(elder_id, 19, 10, [1, 2, 3, 4, 5], today_base)

        elder_insuff = "elder_t14_insuff"
        self._create_elder(elder_insuff)
        self._seed_user_sessions(elder_insuff, 9, 10, [1], today_base)

        with patch.dict(os.environ, {"APP_ENV": "development"}, clear=False), \
             patch("proactive_care.get_proactive_engine", return_value=self.engine), \
             patch("main.get_central_db", return_value=self.db), \
             patch.object(app_main, "client", self.fake_client), \
             patch("main._generate_tts_audio", new=AsyncMock(return_value=b"ID3audio")), \
             patch("main._analyze_utterance_in_background", new=AsyncMock(return_value=None)), \
             patch("main.get_proactive_engine", return_value=self.engine):

            async def _exercise():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    # Short localhost config + simulated time override
                    r_cfg = await client.post("/api/proactive/dev/config", json={
                        "grace_period_minutes": 1,
                        "check_interval_seconds": 5,
                        "cooldown_minutes": 1,
                        "simulated_time": "2026-12-04T09:32:00+05:30",
                    })
                    self.assertEqual(r_cfg.status_code, 200)
                    self.assertEqual(r_cfg.json()["config"]["grace_period_minutes"], 1)

                    # Condition A: Insufficient interaction history
                    r_ins = await client.post(f"/api/proactive/dev/trigger/{elder_insuff}", json={})
                    self.assertEqual(r_ins.status_code, 200)
                    self.assertIsNone(r_ins.json()["checkin_initiated"])
                    self.assertEqual(r_ins.json()["diagnostic"]["reason"], "insufficient_history")

                    # Condition B: Quiet hours (using simulated_time override)
                    r_quiet = await client.post(f"/api/proactive/dev/trigger/{elder_id}", json={
                        "simulated_time": "2026-12-04T23:00:00+05:30",
                    })
                    self.assertEqual(r_quiet.status_code, 200)
                    self.assertEqual(r_quiet.json()["diagnostic"]["reason"], "quiet_hours")

                    # Condition C: Active conversation blocks trigger (simulated at 2026-12-04T09:32+05:30)
                    self.db.start_interaction_session(
                        elder_id=elder_id,
                        session_id="active_conv_t14",
                        start_time=datetime(2026, 12, 4, 9, 25, tzinfo=IST).astimezone(timezone.utc).isoformat(),
                        interaction_type="user_initiated",
                        interaction_source="voice",
                    )
                    import sqlite3
                    sim_active_ts = datetime(2026, 12, 4, 9, 28, tzinfo=IST).astimezone(timezone.utc).isoformat()
                    with sqlite3.connect(str(self.db.sqlite_path)) as sconn:
                        sconn.execute(
                            "UPDATE interaction_sessions SET updated_at = ? WHERE elder_id = ? AND session_id = ?",
                            (sim_active_ts, elder_id, "active_conv_t14"),
                        )
                        sconn.commit()
                    r_act = await client.post(f"/api/proactive/dev/trigger/{elder_id}", json={})
                    self.assertEqual(r_act.json()["diagnostic"]["reason"], "active_conversation")
                    self.db.end_interaction_session(
                        elder_id=elder_id,
                        session_id="active_conv_t14",
                        end_time=sim_active_ts,
                        status="completed",
                    )

                    # Condition D: Elder already interacted in 09:00 slot
                    r_alr = await client.post(f"/api/proactive/dev/trigger/{elder_id}", json={})
                    self.assertEqual(r_alr.json()["diagnostic"]["reason"], "no_missed_period")

                    # Condition E: Medication reminder approaching (15:40 med while triggering at 15:32)
                    self.db.save_medicine(
                        Medicine(
                            id="med_t14_fixture",
                            elder_id=elder_id,
                            name="FixtureMed",
                            dosage="10 mg",
                            schedules=[MedicationDosageSchedule(time_of_day="15:40", dose="1 tablet")],
                            is_active=True,
                        )
                    )
                    r_med_app = await client.post(f"/api/proactive/dev/trigger/{elder_id}", json={
                        "simulated_time": "2026-12-04T15:32:00+05:30",
                    })
                    self.assertEqual(r_med_app.json()["diagnostic"]["reason"], "medication_priority")

                    # Condition F: Missed frequent interaction period (at 15:32 once med moved to 16:00)
                    self.db.save_medicine(
                        Medicine(
                            id="med_t14_fixture",
                            elder_id=elder_id,
                            name="FixtureMed",
                            dosage="10 mg",
                            schedules=[MedicationDosageSchedule(time_of_day="16:00", dose="1 tablet")],
                            is_active=True,
                        )
                    )
                    r_miss = await client.post(f"/api/proactive/dev/trigger/{elder_id}", json={
                        "simulated_time": "2026-12-04T15:32:00+05:30",
                    })
                    self.assertEqual(r_miss.status_code, 200)
                    chk = r_miss.json()["checkin_initiated"]
                    self.assertIsNotNone(chk)
                    self.assertEqual(r_miss.json()["diagnostic"]["status"], "initiated")

                    # Verify duplicate prevention (calling again + parallel triggers produce 0 new check-ins)
                    r_dup = await client.post(f"/api/proactive/dev/trigger/{elder_id}", json={
                        "simulated_time": "2026-12-04T15:32:00+05:30",
                    })
                    self.assertIsNone(r_dup.json()["checkin_initiated"])
                    self.assertEqual(r_dup.json()["diagnostic"]["reason"], "unanswered_checkin")

                    # Verify actual delivery via pending endpoint + TTS audio + delivered ack + DB persistence
                    r_pend = await client.get(f"/api/proactive/pending/{elder_id}")
                    self.assertEqual(r_pend.status_code, 200)
                    self.assertEqual(len(r_pend.json()["checkins"]), 1)
                    self.assertEqual(r_pend.json()["checkins"][0]["id"], chk["id"])

                    r_ack = await client.post(f"/api/proactive/{chk['id']}/delivered")
                    self.assertEqual(r_ack.status_code, 200)
                    self.assertTrue(r_ack.json()["checkin"]["delivered_to_client"])

                    # Condition G: Medication reminder becomes due during proactive exchange -> 1st exchange completes, then reminder delivered
                    self.db.save_medicine(
                        Medicine(
                            id="med_t14_fixture",
                            elder_id=elder_id,
                            name="FixtureMed",
                            dosage="10 mg",
                            schedules=[MedicationDosageSchedule(time_of_day="15:33", dose="1 tablet")],
                            is_active=True,
                        )
                    )
                    r_due = await client.post(f"/api/proactive/dev/trigger/{elder_id}", json={
                        "simulated_time": "2026-12-04T15:33:10+05:30",
                    })
                    self.assertEqual(len(r_due.json()["reminders_queued"]), 1)
                    self.assertEqual(len(r_due.json()["reminders_delivered"]), 0)

                    # Elder responds -> completes check-in and receives follow-up reminder in same session
                    r_chat = await client.post("/chat", json={
                        "elder_id": elder_id,
                        "session_id": chk["session_id"],
                        "message": "സുഖമാണ്, ഞാൻ പത്രം വായിക്കുകയായിരുന്നു.",
                        "history": [{"role": "model", "text": chk["prompt_text"]}],
                    })
                    self.assertEqual(r_chat.status_code, 200)
                    self.assertEqual(len(r_chat.json()["follow_up_messages"]), 1)
                    self.assertIn("FixtureMed", r_chat.json()["follow_up_messages"][0]["text"])

                    sess_msgs = self.db.get_session_messages(elder_id, chk["session_id"])
                    self.assertEqual(len(sess_msgs), 4)

                    # Condition H: Daily limit (max_checkins_per_day = 1)
                    await client.post("/api/proactive/dev/config", json={"max_checkins_per_day": 1})
                    r_lim = await client.post(f"/api/proactive/dev/trigger/{elder_id}", json={
                        "simulated_time": "2026-12-04T19:32:00+05:30",
                    })
                    self.assertIsNone(r_lim.json()["checkin_initiated"])
                    self.assertEqual(r_lim.json()["diagnostic"]["reason"], "daily_limit")

                    # Reset config cleanly
                    r_rst = await client.post("/api/proactive/dev/config", json={"reset": True})
                    self.assertEqual(r_rst.status_code, 200)
                    self.assertIsNone(r_rst.json()["simulated_now_utc"])

            asyncio.run(_exercise())

    def test_15_dev_endpoints_disabled_in_production(self):
        """15. Development endpoints and time/config overrides are inaccessible in production."""
        elder_id = "elder_t15_prod"
        self._create_elder(elder_id)

        with patch.dict(os.environ, {"APP_ENV": "production"}, clear=False), \
             patch("proactive_care.get_proactive_engine", return_value=self.engine):

            with self.assertRaises(RuntimeError):
                self.engine.set_simulated_now(datetime(2026, 12, 4, 10, 0, tzinfo=IST))
            with self.assertRaises(RuntimeError):
                self.engine.apply_dev_config({"grace_period_minutes": 1})

            async def _check_http():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    r1 = await client.get("/api/proactive/dev/status")
                    r2 = await client.post("/api/proactive/dev/config", json={"grace_period_minutes": 1})
                    r3 = await client.post(f"/api/proactive/dev/trigger/{elder_id}", json={})
                    self.assertEqual(r1.status_code, 404)
                    self.assertEqual(r2.status_code, 404)
                    self.assertEqual(r3.status_code, 404)

            asyncio.run(_check_http())


if __name__ == "__main__":
    unittest.main()
