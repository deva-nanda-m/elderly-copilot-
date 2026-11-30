"""
Comprehensive tests for session-level interaction tracking in `interaction_sessions`:
1. Schema & UNIQUE(elder_id, session_id) constraint
2. Session lifecycle (start -> multi-turn chat_messages -> end with duration & completed status)
3. Unexpected closure / incomplete & system-initiated sessions
4. Duplicate prevention (duplicate message IDs, duplicate /chat retries, duplicate /api/sync batches)
5. FastAPI endpoint integration (/chat, /api/sessions/start, /api/sessions/end, /api/elders/{elder_id}/sessions, /api/sync)
6. Idempotent migration backfill from historical chat_messages
"""

import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
for path in (str(BACKEND_DIR), str(PROJECT_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

# Ensure GEMINI_API_KEY exists when importing main in isolated test environments
os.environ.setdefault("GEMINI_API_KEY", "test_dummy_key_for_unit_tests")

import httpx
from auth.security import create_access_token
from backend.database.mongodb import CentralDatabase
from backend.database.schemas import (
    ChatMessageRecord,
    MessageRole,
    SyncActionType,
    SyncOperation,
)
from backend.migrate_interaction_sessions import run_migration


class TestInteractionSessions(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmp_dir.name) / "test_central.db"
        self.db = CentralDatabase(sqlite_path=self.db_path)

    def tearDown(self):
        import gc
        gc.collect()
        self.tmp_dir.cleanup()

    def test_01_table_schema_and_unique_constraint(self):
        """Verify interaction_sessions columns and UNIQUE(elder_id, session_id) constraint."""
        with sqlite3.connect(str(self.db_path)) as conn:
            cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(interaction_sessions)").fetchall()
            }
            expected = {
                "session_id",
                "elder_id",
                "start_time",
                "end_time",
                "duration",
                "message_count",
                "user_message_count",
                "assistant_message_count",
                "interaction_type",
                "interaction_source",
                "status",
                "created_at",
                "updated_at",
            }
            self.assertTrue(expected.issubset(cols))

            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                INSERT INTO interaction_sessions
                (session_id, elder_id, start_time, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("sess_1", "elder_1", now, now, now),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO interaction_sessions
                    (session_id, elder_id, start_time, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    ("sess_1", "elder_1", now, now, now),
                )

    def test_02_session_lifecycle_and_single_record_per_session(self):
        """Multiple messages in one session update a single session record and calculate duration on end."""
        t0 = datetime(2026, 11, 29, 8, 0, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(seconds=15)
        t2 = t0 + timedelta(seconds=90)
        t3 = t0 + timedelta(seconds=95)
        t_end = t0 + timedelta(minutes=3)

        started = self.db.start_interaction_session(
            elder_id="elder_101",
            session_id="sess_morning",
            start_time=t0.isoformat(),
            interaction_type="user_initiated",
            interaction_source="voice",
        )
        self.assertEqual(started.status, "active")
        self.assertIsNone(started.end_time)
        self.assertEqual(started.message_count, 0)

        # Turn 1 (voice)
        self.db.save_chat_message(ChatMessageRecord(
            id="m1", elder_id="elder_101", session_id="sess_morning",
            role=MessageRole.USER, text="സുഖമാണോ?", timestamp=t0.isoformat(),
            metadata={"interaction_type": "user_initiated", "interaction_source": "voice"},
        ))
        self.db.save_chat_message(ChatMessageRecord(
            id="m2", elder_id="elder_101", session_id="sess_morning",
            role=MessageRole.ASSISTANT, text="സുഖമാണ് അപ്പൂപ്പാ!", timestamp=t1.isoformat(),
            metadata={"interaction_type": "user_initiated", "interaction_source": "voice"},
        ))

        # Turn 2 (text -> mixed source)
        self.db.save_chat_message(ChatMessageRecord(
            id="m3", elder_id="elder_101", session_id="sess_morning",
            role=MessageRole.USER, text="മരുന്ന് കഴിച്ചു", timestamp=t2.isoformat(),
            metadata={"interaction_type": "user_initiated", "interaction_source": "text"},
        ))
        self.db.save_chat_message(ChatMessageRecord(
            id="m4", elder_id="elder_101", session_id="sess_morning",
            role=MessageRole.ASSISTANT, text="മിടുക്കൻ!", timestamp=t3.isoformat(),
            metadata={"interaction_type": "user_initiated", "interaction_source": "text"},
        ))

        mid_session = self.db.get_interaction_session("elder_101", "sess_morning")
        self.assertIsNotNone(mid_session)
        self.assertEqual(mid_session.message_count, 4)
        self.assertEqual(mid_session.user_message_count, 2)
        self.assertEqual(mid_session.assistant_message_count, 2)
        self.assertEqual(mid_session.interaction_source, "mixed")
        self.assertEqual(mid_session.status, "active")

        ended = self.db.end_interaction_session(
            elder_id="elder_101",
            session_id="sess_morning",
            end_time=t_end.isoformat(),
            status="completed",
        )
        self.assertIsNotNone(ended)
        self.assertEqual(ended.status, "completed")
        self.assertEqual(ended.end_time, t_end.isoformat())
        self.assertEqual(ended.duration, 180.0)

        # Verify exactly 1 session row and all 4 chat_messages preserved
        sessions = self.db.get_interaction_sessions("elder_101")
        self.assertEqual(len(sessions), 1)
        history = self.db.get_chat_history("elder_101")
        self.assertEqual(len(history), 4)

    def test_03_duplicate_messages_and_offline_sync_idempotency(self):
        """Duplicate message saves and replayed offline sync batches never duplicate sessions or inflate counts."""
        t0 = datetime(2026, 11, 29, 9, 0, 0, tzinfo=timezone.utc).isoformat()
        t1 = datetime(2026, 11, 29, 9, 1, 0, tzinfo=timezone.utc).isoformat()

        msg = ChatMessageRecord(
            id="dup_msg_1",
            elder_id="elder_dup",
            session_id="sess_dup",
            role=MessageRole.USER,
            text="ഹലോ",
            timestamp=t0,
            metadata={"interaction_type": "user_initiated", "interaction_source": "text"},
        )
        self.db.save_chat_message(msg)
        self.db.save_chat_message(msg)  # duplicate save

        sess = self.db.get_interaction_session("elder_dup", "sess_dup")
        self.assertEqual(sess.message_count, 1)
        self.assertEqual(sess.user_message_count, 1)

        ops = [
            SyncOperation(
                operation_id="op_msg_2",
                elder_id="elder_dup",
                action=SyncActionType.INSERT_MESSAGE,
                entity_id="dup_msg_2",
                data={
                    "session_id": "sess_dup",
                    "role": "assistant",
                    "text": "നമസ്കാരം!",
                    "metadata": {"interaction_type": "user_initiated", "interaction_source": "text"},
                },
                client_timestamp=t1,
            ),
            SyncOperation(
                operation_id="op_end_dup",
                elder_id="elder_dup",
                action=SyncActionType.END_SESSION,
                entity_id="sess_dup",
                data={"session_id": "sess_dup", "end_time": t1, "status": "interrupted"},
                client_timestamp=t1,
            ),
        ]
        res1 = self.db.process_sync_batch("elder_dup", ops)
        res2 = self.db.process_sync_batch("elder_dup", ops)
        self.assertEqual(res1.processed_count, 2)
        self.assertEqual(res2.processed_count, 2)

        sessions = self.db.get_interaction_sessions("elder_dup")
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].message_count, 2)
        self.assertEqual(sessions[0].user_message_count, 1)
        self.assertEqual(sessions[0].assistant_message_count, 1)
        self.assertEqual(sessions[0].status, "interrupted")
        self.assertEqual(sessions[0].duration, 60.0)

    def test_04_idempotent_migration_backfill_from_existing_chat_messages(self):
        """Backfill groups historical chat_messages cleanly and marks completed only when two-way exchange exists."""
        raw_db_path = Path(self.tmp_dir.name) / "legacy_central.db"
        t0 = datetime(2026, 10, 10, 7, 0, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(seconds=30)
        t2 = t0 + timedelta(seconds=120)

        with sqlite3.connect(str(raw_db_path)) as conn:
            conn.execute("""
                CREATE TABLE elders (elder_id TEXT PRIMARY KEY);
            """)
            conn.execute("""
                CREATE TABLE chat_messages (
                    id TEXT PRIMARY KEY,
                    elder_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    audio_url TEXT,
                    timestamp TEXT NOT NULL,
                    metadata_json TEXT
                );
            """)
            # Session A: complete two-way exchange (3 messages: 2 user, 1 assistant)
            conn.executemany(
                "INSERT INTO chat_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("m_a1", "elder_h1", "sess_complete", "user", "Hi", None, t0.isoformat(), "{}"),
                    ("m_a2", "elder_h1", "sess_complete", "assistant", "Hello", None, t1.isoformat(), "{}"),
                    ("m_a3", "elder_h1", "sess_complete", "user", "Thanks", None, t2.isoformat(), "{}"),
                    # Session B: one-sided user message -> incomplete
                    ("m_b1", "elder_h1", "sess_incomplete", "user", "Offline", None, t0.isoformat(), '{"interaction_source": "voice"}'),
                    # Session C: system-initiated reminder + user ack -> completed & system_initiated
                    ("m_c1", "elder_h2", "sess_sys", "system", "Take pill", None, t0.isoformat(), '{"interaction_type": "system_initiated", "interaction_source": "proactive_reminder"}'),
                    ("m_c2", "elder_h2", "sess_sys", "user", "Taken", None, t1.isoformat(), "{}"),
                ],
            )
            conn.commit()

        stats1 = run_migration(raw_db_path)
        self.assertEqual(stats1["total_groups"], 3)
        self.assertEqual(stats1["inserted"], 3)
        self.assertEqual(stats1["skipped"], 0)

        # Running migration a second time must be a complete no-op
        stats2 = run_migration(raw_db_path)
        self.assertEqual(stats2["total_groups"], 3)
        self.assertEqual(stats2["inserted"], 0)
        self.assertEqual(stats2["skipped"], 3)

        migrated_db = CentralDatabase(sqlite_path=raw_db_path)
        s_comp = migrated_db.get_interaction_session("elder_h1", "sess_complete")
        self.assertEqual(s_comp.status, "completed")
        self.assertEqual(s_comp.message_count, 3)
        self.assertEqual(s_comp.user_message_count, 2)
        self.assertEqual(s_comp.assistant_message_count, 1)
        self.assertEqual(s_comp.duration, 120.0)
        self.assertEqual(s_comp.start_time, t0.isoformat())
        self.assertEqual(s_comp.end_time, t2.isoformat())

        s_inc = migrated_db.get_interaction_session("elder_h1", "sess_incomplete")
        self.assertEqual(s_inc.status, "incomplete")
        self.assertEqual(s_inc.user_message_count, 1)
        self.assertEqual(s_inc.assistant_message_count, 0)
        self.assertEqual(s_inc.interaction_source, "voice")

        s_sys = migrated_db.get_interaction_session("elder_h2", "sess_sys")
        self.assertEqual(s_sys.status, "completed")
        self.assertEqual(s_sys.interaction_type, "system_initiated")
        self.assertEqual(s_sys.interaction_source, "proactive_reminder")

        # Original chat_messages untouched
        with sqlite3.connect(str(raw_db_path)) as conn:
            msg_total = conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
            self.assertEqual(msg_total, 6)

    def test_05_fastapi_chat_and_session_endpoints(self):
        """End-to-end API test: multiple /chat requests share 1 session record; auth enforced on /api/sessions/*."""
        import main as app_main
        import auth.router as auth_router

        elder_id = "elder_api_test"
        other_id = "elder_other_test"
        token = create_access_token(elder_id=elder_id, login_identifier="api_elder", name="Appooppan")
        other_token = create_access_token(elder_id=other_id, login_identifier="other_elder", name="Other")
        headers = {"Authorization": f"Bearer {token}"}

        fake_resp = SimpleNamespace(text="സുഖമാണ് അപ്പൂപ്പാ.")
        fake_client = SimpleNamespace(
            models=SimpleNamespace(generate_content=lambda *args, **kwargs: fake_resp)
        )

        with patch("main.get_central_db", return_value=self.db), \
             patch("auth.router.get_central_db", return_value=self.db), \
             patch("backend.auth.router.get_central_db", return_value=self.db), \
             patch.object(app_main, "client", fake_client), \
             patch("main._generate_tts_audio", new=AsyncMock(return_value=b"ID3testaudio")), \
             patch("main._analyze_utterance_in_background", new=AsyncMock(return_value=None)):

            async def _run_api_flow():
                transport = httpx.ASGITransport(app=app_main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    # 1. Start session
                    r_start = await client.post(
                        "/api/sessions/start",
                        headers=headers,
                        json={
                            "elder_id": elder_id,
                            "session_id": "sess_api_1",
                            "interaction_type": "user_initiated",
                            "interaction_source": "voice",
                        },
                    )
                    self.assertEqual(r_start.status_code, 200)
                    self.assertEqual(r_start.json()["status"], "active")

                    # 2. First /chat turn
                    r_chat1 = await client.post(
                        "/chat",
                        json={
                            "message": "കുഞ്ചൂ, സുഖമാണോ?",
                            "elder_id": elder_id,
                            "session_id": "sess_api_1",
                            "message_id": "api_msg_1",
                            "interaction_type": "user_initiated",
                            "interaction_source": "voice",
                        },
                    )
                    self.assertEqual(r_chat1.status_code, 200)

                    # 3. Duplicate retry of same /chat request (same message_id)
                    r_chat1_dup = await client.post(
                        "/chat",
                        json={
                            "message": "കുഞ്ചൂ, സുഖമാണോ?",
                            "elder_id": elder_id,
                            "session_id": "sess_api_1",
                            "message_id": "api_msg_1",
                            "interaction_type": "user_initiated",
                            "interaction_source": "voice",
                        },
                    )
                    self.assertEqual(r_chat1_dup.status_code, 200)

                    # 4. Second /chat turn in same session
                    r_chat2 = await client.post(
                        "/chat",
                        json={
                            "message": "ഇന്ന് എന്തൊക്കെയുണ്ട് വിശേഷം?",
                            "elder_id": elder_id,
                            "session_id": "sess_api_1",
                            "message_id": "api_msg_2",
                            "interaction_type": "user_initiated",
                            "interaction_source": "voice",
                        },
                    )
                    self.assertEqual(r_chat2.status_code, 200)

                    # 5. End session
                    r_end = await client.post(
                        "/api/sessions/end",
                        headers=headers,
                        json={"elder_id": elder_id, "session_id": "sess_api_1", "status": "completed"},
                    )
                    self.assertEqual(r_end.status_code, 200)
                    end_data = r_end.json()
                    self.assertEqual(end_data["status"], "completed")
                    self.assertEqual(end_data["message_count"], 4)
                    self.assertEqual(end_data["user_message_count"], 2)
                    self.assertEqual(end_data["assistant_message_count"], 2)
                    self.assertIsNotNone(end_data["duration"])

                    # 6. List sessions and verify isolation
                    r_list = await client.get(f"/api/elders/{elder_id}/sessions", headers=headers)
                    self.assertEqual(r_list.status_code, 200)
                    self.assertEqual(len(r_list.json()), 1)

                    r_forbidden = await client.get(
                        f"/api/elders/{elder_id}/sessions",
                        headers={"Authorization": f"Bearer {other_token}"},
                    )
                    self.assertEqual(r_forbidden.status_code, 403)

            asyncio.run(_run_api_flow())


if __name__ == "__main__":
    unittest.main()

