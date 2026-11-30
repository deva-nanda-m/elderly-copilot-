import os
import sys
import unittest
from unittest.mock import AsyncMock
from datetime import datetime, timezone
from fastapi.testclient import TestClient

# Ensure UTF-8 output encoding for Windows CP1252 consoles
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# Add backend directory to sys.path
backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from database.mongodb import CentralDatabase, get_central_db
from database.schemas import Medicine, MedicationDosageSchedule
from auth.security import create_access_token
import main
from main import app

class TestMedicationReminderSystem(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Mock TTS audio generation and background sentiment to prevent external network latency in test environment
        main._generate_tts_audio = AsyncMock(return_value=b"mock_audio_bytes")
        main._analyze_sentiment_and_health = AsyncMock()

        cls.client = TestClient(app)
        cls.test_user_id = f"test_elder_{int(datetime.now().timestamp())}"
        cls.test_user_id_2 = f"test_elder_other_{int(datetime.now().timestamp())}"
        cls.token = create_access_token(elder_id=cls.test_user_id, login_identifier="test_login", name="Test Elder")

        # Clean/seed database for test user
        cls.db = get_central_db()

        # Seed two medications: Metformin (08:00 AM) and Aspirin (08:00 AM) to test simultaneous medicines!
        cls.med_1 = Medicine(
            id=f"med_metformin_{cls.test_user_id}",
            elder_id=cls.test_user_id,
            name="Metformin",
            dosage="500mg",
            instructions="ഭക്ഷണത്തിന് ശേഷം കഴിക്കുക",
            is_active=True,
            prescribed_by="Dr. Joseph",
            schedules=[
                MedicationDosageSchedule(time_of_day="08:00 AM", dose="1 tablet")
            ]
        )
        cls.med_2 = Medicine(
            id=f"med_aspirin_{cls.test_user_id}",
            elder_id=cls.test_user_id,
            name="Aspirin",
            dosage="75mg",
            instructions="ഒരു ഗ്ലാസ് വെള്ളത്തോടൊപ്പം",
            is_active=True,
            prescribed_by="Dr. Joseph",
            schedules=[
                MedicationDosageSchedule(time_of_day="08:00 AM", dose="1 tablet")
            ]
        )
        # Inactive medication (should NOT generate reminders)
        cls.med_inactive = Medicine(
            id=f"med_inactive_{cls.test_user_id}",
            elder_id=cls.test_user_id,
            name="OldVitamin",
            dosage="100mg",
            is_active=False,
            schedules=[
                MedicationDosageSchedule(time_of_day="08:00 AM", dose="1 tablet")
            ]
        )

        # Seed in database
        cls.db.save_medicine(cls.med_1)
        cls.db.save_medicine(cls.med_2)
        cls.db.save_medicine(cls.med_inactive)

    def test_01_get_medication_schedules(self):
        """Checks retrieving active medication schedules for an elder"""
        response = self.client.get(f"/api/medications/schedule/{self.test_user_id}")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["user_id"], self.test_user_id)
        # Inactive medication must NOT be included
        names = [m["name"] for m in data["medications"]]
        self.assertIn("Metformin", names)
        self.assertIn("Aspirin", names)
        self.assertNotIn("OldVitamin", names)

    def test_02_get_due_medications_simultaneous(self):
        """Tests identifying due medicines with multiple medicines scheduled at the same time"""
        response = self.client.get(
            f"/api/medications/due/{self.test_user_id}",
            params={"target_time": "08:00 AM"}
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["user_id"], self.test_user_id)
        due_names = [m["name"] for m in data["due_medications"]]
        self.assertIn("Metformin", due_names)
        self.assertIn("Aspirin", due_names)
        self.assertEqual(len(data["due_medications"]), 2)

    def test_03_generate_conversational_reminder_message(self):
        """Tests natural Malayalam reminder generation preserving exact names and dosages"""
        payload = {
            "user_id": self.test_user_id,
            "medicines": [
                {"name": "Metformin", "dosage": "500mg"},
                {"name": "Aspirin", "dosage": "75mg"}
            ],
            "scheduled_time": "08:00 AM"
        }
        response = self.client.post("/api/medications/generate-message", json=payload)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("ok") or data.get("success"))
        msg = data["reminder_message"]
        self.assertTrue(len(msg) > 10)
        # Message must preserve exact names
        self.assertIn("Metformin", msg)
        self.assertIn("Aspirin", msg)
        self.assertIn("500mg", msg)
        self.assertIn("75mg", msg)

    def test_04_create_reminder_and_duplicate_prevention(self):
        """Tests unique reminder instance registration and duplicate prevention"""
        reminder_id = f"rem_{self.test_user_id}_0800"
        payload = {
            "reminder_id": reminder_id,
            "user_id": self.test_user_id,
            "medication_id": f"med_metformin_{self.test_user_id}",
            "medicine_name": "Metformin, Aspirin",
            "dosage": "500mg, 75mg",
            "scheduled_datetime": "2026-11-03T08:00:00+05:30",
            "reminder_message": "അമ്മേ, ഇപ്പോൾ നിങ്ങളുടെ മരുന്നുകൾ കഴിക്കേണ്ട സമയമായി."
        }
        res1 = self.client.post("/api/medications/reminders", json=payload)
        self.assertEqual(res1.status_code, 200)
        data1 = res1.json()
        self.assertEqual(data1["reminder"]["delivery_status"], "pending")
        self.assertEqual(data1["reminder"]["adherence_status"], "not_acknowledged")

        # Duplicate call: re-registering the same reminder ID must return existing without duplicate
        res2 = self.client.post("/api/medications/reminders", json=payload)
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()["reminder"]["reminder_id"], reminder_id)

    def test_05_update_delivery_status(self):
        """Verifies delivery status can be marked delivered independently of adherence"""
        reminder_id = f"rem_{self.test_user_id}_0800"
        success = self.db.update_reminder_delivery_status(
            reminder_id,
            delivery_status="delivered",
            delivered_at="2026-11-03T08:00:05+05:30"
        )
        self.assertTrue(success)
        rec = self.db.get_reminder_history_by_id(reminder_id)
        self.assertIsNotNone(rec)
        self.assertEqual(rec.delivery_status, "delivered")
        # Notice: delivery is delivered, but adherence remains not_acknowledged!
        # Delivery must NOT be treated as proof of taking medication.
        self.assertEqual(rec.adherence_status, "not_acknowledged")

    def test_06_acknowledge_reminder_endpoint(self):
        """Tests POST /api/medications/reminders/{reminder_id}/acknowledge"""
        reminder_id = f"rem_{self.test_user_id}_0800"
        payload = {
            "user_id": self.test_user_id,
            "adherence_status": "taken",
            "acknowledged_at": "2026-11-03T08:05:00+05:30",
            "notes": "Elder tapped 'Taken' button"
        }
        res = self.client.post(f"/api/medications/reminders/{reminder_id}/acknowledge", json=payload)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(data["adherence_status"], "taken")
        self.assertIsNotNone(data["reminder"]["acknowledged_at"])

    def test_07_conversational_acknowledgement_via_chat(self):
        """Tests conversational voice acknowledgement via /chat ('കഴിച്ചു' / 'കഴിച്ചില്ല')"""
        # Create a new reminder awaiting acknowledgement
        chat_rem_id = f"rem_chat_{self.test_user_id}_{int(datetime.now().timestamp())}"
        self.client.post("/api/medications/reminders", json={
            "reminder_id": chat_rem_id,
            "user_id": self.test_user_id,
            "medication_id": f"med_metformin_{self.test_user_id}",
            "medicine_name": "Metformin",
            "dosage": "500mg",
            "scheduled_datetime": datetime.now(timezone.utc).isoformat(),
            "reminder_message": "അമ്മേ, ഇപ്പോൾ മരുന്ന് കഴിക്കാൻ സമയമായി."
        })
        # Mark delivered
        self.db.update_reminder_delivery_status(chat_rem_id, delivery_status="delivered")

        # User says "അതെ, കഴിച്ചു" in chat
        chat_res = self.client.post("/chat", json={
            "elder_id": self.test_user_id,
            "session_id": "test_session_1",
            "message": "അതെ, ഞാൻ ഇപ്പോൾ മരുന്ന് കഴിച്ചു",
            "history": []
        })
        self.assertEqual(chat_res.status_code, 200)
        chat_data = chat_res.json()
        self.assertIn("കഴിച്ച", chat_data["response"])

        # Check DB state: adherence must be marked as taken!
        rem = self.db.get_reminder_history_by_id(chat_rem_id)
        self.assertEqual(rem.adherence_status, "taken")

    def test_08_reminder_history_query_and_isolation(self):
        """Tests GET /api/medications/reminder-history/{user_id} and elder isolation"""
        res = self.client.get(f"/api/medications/reminder-history/{self.test_user_id}")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["user_id"], self.test_user_id)
        self.assertTrue(data["count"] >= 2)

        # Other user should see 0 records
        res_other = self.client.get(f"/api/medications/reminder-history/{self.test_user_id_2}")
        self.assertEqual(res_other.status_code, 200)
        self.assertEqual(res_other.json()["count"], 0)

    def test_09_offline_sync_batch_processing(self):
        """Tests offline sync queue batch inserting and acknowledging reminders"""
        sync_rem_id = f"rem_offline_sync_{self.test_user_id}_{int(datetime.now().timestamp())}"
        sync_payload = {
            "elder_id": self.test_user_id,
            "operations": [
                {
                    "operation_id": f"op_log_{sync_rem_id}",
                    "elder_id": self.test_user_id,
                    "action": "log_reminder_history",
                    "entity_id": sync_rem_id,
                    "data": {
                        "reminder_id": sync_rem_id,
                        "user_id": self.test_user_id,
                        "medication_id": f"med_metformin_{self.test_user_id}",
                        "medicine_name": "Metformin",
                        "dosage": "500mg",
                        "scheduled_datetime": "2026-11-03T14:00:00+05:30",
                        "notification_delivered_at": "2026-11-03T14:00:05+05:30",
                        "reminder_message": "ഓർമ്മപ്പെടുത്തൽ സന്ദേശം",
                        "delivery_status": "delivered",
                        "adherence_status": "not_acknowledged"
                    },
                    "client_timestamp": "2026-11-03T14:00:05+05:30",
                    "status": "pending"
                },
                {
                    "operation_id": f"op_ack_{sync_rem_id}",
                    "elder_id": self.test_user_id,
                    "action": "acknowledge_reminder",
                    "entity_id": sync_rem_id,
                    "data": {
                        "reminder_id": sync_rem_id,
                        "adherence_status": "taken",
                        "acknowledged_at": "2026-11-03T14:05:00+05:30",
                        "notes": "Acknowledged while offline"
                    },
                    "client_timestamp": "2026-11-03T14:05:00+05:30",
                    "status": "pending"
                }
            ]
        }
        sync_res = self.client.post(
            "/api/sync",
            json=sync_payload,
            headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual(sync_res.status_code, 200)
        sync_data = sync_res.json()
        self.assertEqual(sync_data["processed_count"], 2)
        self.assertIn(f"op_log_{sync_rem_id}", sync_data["synced_operations"])
        self.assertIn(f"op_ack_{sync_rem_id}", sync_data["synced_operations"])

        # Verify synced state in database
        synced_rem = self.db.get_reminder_history_by_id(sync_rem_id)
        self.assertIsNotNone(synced_rem)
        self.assertEqual(synced_rem.adherence_status, "taken")

if __name__ == "__main__":
    unittest.main()
