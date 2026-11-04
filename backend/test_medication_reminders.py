"""
Test suite for Proactive Medication Reminders & Backend Adherence Sync.
Validates:
1. Authorized elder medication schedule registration (POST /api/elders/{elder_id}/medications)
2. Authorized elder medication schedule retrieval (GET /api/elders/{elder_id}/medications)
3. Data isolation & 403 Forbidden protection between different elders
4. Adherence dose response logging (POST /api/elders/{elder_id}/medication-logs)
5. Adherence log retrieval (GET /api/elders/{elder_id}/medication-logs)
6. Offline sync with action 'log_medication' (POST /api/sync)
7. Duplicate prevention / idempotency on repeated sync operations
"""

import os
import sys
import unittest
from datetime import datetime, timezone

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi.testclient import TestClient
from main import app
from backend.database.mongodb import get_central_db


class TestMedicationRemindersBackend(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

        # 1. Register Elder 1
        u1 = f"elder1_{os.urandom(4).hex()}"
        res1 = cls.client.post("/api/auth/signup", json={
            "name": "മാധവൻ നായർ",
            "login_identifier": u1,
            "password": "Password123!",
        })
        cls.token1 = res1.json()["access_token"]
        cls.elder_id1 = res1.json()["elder"]["elder_id"]

        # 2. Register Elder 2
        u2 = f"elder2_{os.urandom(4).hex()}"
        res2 = cls.client.post("/api/auth/signup", json={
            "name": "കല്യാണിയമ്മ",
            "login_identifier": u2,
            "password": "Password123!",
        })
        cls.token2 = res2.json()["access_token"]
        cls.elder_id2 = res2.json()["elder"]["elder_id"]

    def test_01_register_and_get_authorized_medications(self):
        headers = {"Authorization": f"Bearer {self.token1}"}

        # Register prescribed medication
        med_payload = {
            "name": "Metformin",
            "dosage": "500 mg",
            "schedules": [
                {"time": "08:00 AM", "dose": "1 tablet", "meal_relation": "after_breakfast"},
                {"time": "20:00", "dose": "1 tablet", "meal_relation": "after_dinner"},
            ],
            "instructions": "ഭക്ഷണത്തിന് ശേഷം വെള്ളത്തോടൊപ്പം കഴിക്കുക",
            "prescribed_by": "ഡോ. സുരേഷ് കുമാർ (Authorized Physician)",
        }
        res_post = self.client.post(
            f"/api/elders/{self.elder_id1}/medications",
            json=med_payload,
            headers=headers,
        )
        self.assertEqual(res_post.status_code, 200)
        self.assertTrue(res_post.json()["ok"])
        med_id = res_post.json()["medication"]["id"]

        # Fetch prescribed medications
        res_get = self.client.get(
            f"/api/elders/{self.elder_id1}/medications",
            headers=headers,
        )
        self.assertEqual(res_get.status_code, 200)
        meds = res_get.json()["medications"]
        self.assertGreaterEqual(len(meds), 1)
        found = next((m for m in meds if m["id"] == med_id), None)
        self.assertIsNotNone(found)
        self.assertEqual(found["name"], "Metformin")
        self.assertEqual(found["dosage"], "500 mg")
        self.assertEqual(found["instructions"], "ഭക്ഷണത്തിന് ശേഷം വെള്ളത്തോടൊപ്പം കഴിക്കുക")

    def test_02_strict_elder_data_isolation(self):
        """Elder 2 cannot view or register medications for Elder 1."""
        headers2 = {"Authorization": f"Bearer {self.token2}"}

        # Attempt to view Elder 1's medications with Elder 2's token
        res_view = self.client.get(
            f"/api/elders/{self.elder_id1}/medications",
            headers=headers2,
        )
        self.assertEqual(res_view.status_code, 403)

        # Attempt to add medication for Elder 1 with Elder 2's token
        res_add = self.client.post(
            f"/api/elders/{self.elder_id1}/medications",
            json={"name": "Fake Med", "dosage": "100 mg"},
            headers=headers2,
        )
        self.assertEqual(res_add.status_code, 403)

    def test_03_record_and_get_adherence_logs(self):
        headers = {"Authorization": f"Bearer {self.token1}"}
        now_iso = datetime.now(timezone.utc).isoformat()

        # Log 'taken'
        res_log1 = self.client.post(
            f"/api/elders/{self.elder_id1}/medication-logs",
            json={
                "medicine_id": "med_metformin",
                "medicine_name": "Metformin",
                "scheduled_time": "08:00 AM",
                "taken_status": "taken",
                "notes": "Elder responded 'കഴിച്ചു' via voice prompt",
                "timestamp": now_iso,
            },
            headers=headers,
        )
        self.assertEqual(res_log1.status_code, 200)
        self.assertTrue(res_log1.json()["ok"])

        # Log 'snoozed' (Remind Later)
        res_log2 = self.client.post(
            f"/api/elders/{self.elder_id1}/medication-logs",
            json={
                "medicine_id": "med_metformin",
                "medicine_name": "Metformin",
                "scheduled_time": "12:00 PM",
                "taken_status": "snoozed",
                "notes": "Elder responded 'പിന്നീട്'",
                "timestamp": now_iso,
            },
            headers=headers,
        )
        self.assertEqual(res_log2.status_code, 200)

        # Retrieve adherence logs
        res_get_logs = self.client.get(
            f"/api/elders/{self.elder_id1}/medication-logs",
            headers=headers,
        )
        self.assertEqual(res_get_logs.status_code, 200)
        logs = res_get_logs.json()["logs"]
        self.assertGreaterEqual(len(logs), 2)
        statuses = [l["taken_status"] for l in logs]
        self.assertIn("taken", statuses)
        self.assertIn("snoozed", statuses)

    def test_04_idempotent_offline_sync_for_medication_logs(self):
        """Offline medication log queue synced via /api/sync idempotently."""
        headers = {"Authorization": f"Bearer {self.token1}"}
        now_iso = datetime.now(timezone.utc).isoformat()
        op_id = f"op_offline_med_{os.urandom(4).hex()}"

        sync_payload = {
            "elder_id": self.elder_id1,
            "operations": [
                {
                    "operation_id": op_id,
                    "elder_id": self.elder_id1,
                    "action": "log_medication",
                    "entity_id": f"log_sync_{os.urandom(4).hex()}",
                    "data": {
                        "medicine_id": "med_metformin",
                        "medicine_name": "Metformin",
                        "scheduled_time": "08:00 AM",
                        "taken_status": "taken",
                        "notes": "Synced from offline SQLite queue",
                    },
                    "client_timestamp": now_iso,
                    "status": "pending",
                }
            ],
        }

        # 1. First sync attempt
        res_sync1 = self.client.post("/api/sync", json=sync_payload, headers=headers)
        self.assertEqual(res_sync1.status_code, 200)
        data1 = res_sync1.json()
        self.assertIn(op_id, data1["synced_operations"])

        # 2. Duplicate sync attempt (idempotency check)
        res_sync2 = self.client.post("/api/sync", json=sync_payload, headers=headers)
        self.assertEqual(res_sync2.status_code, 200)
        data2 = res_sync2.json()
        self.assertIn(op_id, data2["synced_operations"])
        self.assertEqual(data2["rejected_operations"], [])


if __name__ == "__main__":
    unittest.main()
