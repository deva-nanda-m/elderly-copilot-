"""
Comprehensive Test Suite for Emergency SOS Feature.
Validates:
1. Successful elder Emergency SOS trigger with details, timestamp, and location.
2. Duplicate alert prevention and debouncing within cooldown window.
3. Cancellation of accidental alerts by the elder.
4. Missing emergency contact and location permission fallback.
5. Strict caregiver authorization: only linked caregivers receive and manage alerts.
6. Unrelated caregivers cannot acknowledge or resolve other elders' alerts (403 Forbidden).
7. Complete caregiver lifecycle: Active -> Acknowledged -> Resolved.
8. Gender-neutral Malayalam voice feedback and pre-synthesized TTS audio stream URL.
"""

import os
import sys
import secrets
import unittest
from datetime import datetime, timezone

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi.testclient import TestClient
from main import app
from database.mongodb import get_central_db
from database.schemas import ElderInDB, CaregiverInDB, EmergencyAlertStatus
from auth.security import create_access_token, create_caregiver_access_token, hash_password


class TestEmergencySos(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.db = get_central_db()

        cls.elder_id = f"test_elder_sos_{secrets.token_hex(4)}"
        cls.caregiver_id = f"test_cg_sos_{secrets.token_hex(4)}"
        cls.unlinked_cg_id = f"test_cg_unlinked_{secrets.token_hex(4)}"

        # Create Caregiver in central DB
        cg = CaregiverInDB(
            caregiver_id=cls.caregiver_id,
            email="sos.nurse@eldercare.test",
            name="Nurse Devika",
            role="nurse",
            hashed_password=hash_password("Pass123!"),
            linked_elder_ids=[cls.elder_id],
        )
        cls.db.save_caregiver(cg)

        # Create Unlinked Caregiver
        unlinked_cg = CaregiverInDB(
            caregiver_id=cls.unlinked_cg_id,
            email="stranger.nurse@eldercare.test",
            name="Stranger Nurse",
            role="family",
            hashed_password=hash_password("Pass123!"),
            linked_elder_ids=[],
        )
        cls.db.save_caregiver(unlinked_cg)

        # Create Elder in central DB
        elder = ElderInDB(
            elder_id=cls.elder_id,
            login_identifier="sos_elder_001",
            name="Krishnan Namboothiri",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code="CARE-SOS1",
            caregiver_name="Nurse Devika",
            caregiver_phone="+91 9847111222",
            emergency_contact="+91 9447333444",
            phone_number="+91 9847000111",
            address="Palakkad, Kerala",
            gender="male",
            age=84,
        )
        cls.db.save_elder(elder)

        # Tokens
        cls.elder_token = create_access_token(cls.elder_id, "sos_elder_001", "Krishnan Namboothiri")
        cls.caregiver_token = create_caregiver_access_token(cls.caregiver_id, "sos.nurse@eldercare.test", "Nurse Devika")
        cls.unlinked_cg_token = create_caregiver_access_token(cls.unlinked_cg_id, "stranger.nurse@eldercare.test", "Stranger Nurse")

    def test_01_trigger_emergency_sos_successful(self):
        """Validates successful SOS creation with location, contacts, and Malayalam voice response."""
        payload = {
            "elder_id": self.elder_id,
            "location": {
                "latitude": 10.7867,
                "longitude": 76.6548,
                "address": "Palakkad Town, Kerala",
                "accuracy": 15.0,
            },
            "notes": "വീഴ്ച പറ്റി, എഴുന്നേൽക്കാൻ കഴിയുന്നില്ല (Fell down, unable to stand)",
        }

        res = self.client.post(
            "/api/emergency/sos",
            headers={"Authorization": f"Bearer {self.elder_token}"},
            json=payload,
        )
        self.assertEqual(res.status_code, 201, res.text)
        data = res.json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["is_duplicate"])
        self.assertIn("alert", data)

        alert = data["alert"]
        self.assertEqual(alert["elder_id"], self.elder_id)
        self.assertEqual(alert["elder_name"], "Krishnan Namboothiri")
        self.assertEqual(alert["status"], "active")
        self.assertEqual(alert["emergency_contact"], "+91 9447333444")
        self.assertEqual(alert["caregiver_name"], "Nurse Devika")
        self.assertIsNotNone(alert["location"])
        self.assertEqual(alert["location"]["latitude"], 10.7867)

        # Spoken text is gender-neutral and reassuring
        self.assertIn("സഹായത്തിനായുള്ള സന്ദേശം കെയർഗിവർക്ക് അയച്ചിട്ടുണ്ട്", data["spoken_text"])
        self.assertIn("audio_url", data)
        self.assertTrue(data["audio_url"].startswith("/api/tts/stream/"))

    def test_02_duplicate_prevention_within_cooldown(self):
        """Triggering SOS again within 60 seconds returns existing alert without spam duplicates."""
        payload = {
            "elder_id": self.elder_id,
            "notes": "Second accidental click",
        }
        res = self.client.post(
            "/api/emergency/sos",
            headers={"Authorization": f"Bearer {self.elder_token}"},
            json=payload,
        )
        self.assertEqual(res.status_code, 201)
        data = res.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["is_duplicate"])
        self.assertIn("നിലവിൽ അയച്ചിട്ടുണ്ട്", data["message"])

    def test_03_missing_emergency_contact_and_location_fallback(self):
        """Elders without explicit emergency contact or location fall back gracefully without failing."""
        sparse_elder_id = "test_elder_sparse_002"
        sparse_elder = ElderInDB(
            elder_id=sparse_elder_id,
            login_identifier="sparse_elder",
            name="Thankamani",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code="CARE-SPAR",
            caregiver_name="Nurse Devika",
            emergency_contact=None,
            phone_number="+91 9895000000",
            gender="female",
            age=79,
        )
        self.db.save_elder(sparse_elder)
        sparse_token = create_access_token(sparse_elder_id, "sparse_elder", "Thankamani")

        # Payload without location coordinates
        payload = {
            "elder_id": sparse_elder_id,
            "location": None,
            "notes": "Emergency assistance needed",
        }
        res = self.client.post(
            "/api/emergency/sos",
            headers={"Authorization": f"Bearer {sparse_token}"},
            json=payload,
        )
        self.assertEqual(res.status_code, 201)
        alert = res.json()["alert"]
        self.assertEqual(alert["elder_name"], "Thankamani")
        # Falls back to phone_number
        self.assertEqual(alert["emergency_contact"], "+91 9895000000")
        self.assertIsNone(alert["location"])

    def test_04_caregiver_alert_retrieval_and_authorization_isolation(self):
        """Only linked caregivers can view the elder's emergency alerts."""
        # 1. Linked caregiver sees alerts
        res_linked = self.client.get(
            "/api/caregiver/emergency-alerts",
            headers={"Authorization": f"Bearer {self.caregiver_token}"},
        )
        self.assertEqual(res_linked.status_code, 200)
        alerts = res_linked.json()["alerts"]
        elder_ids = [a["elder_id"] for a in alerts]
        self.assertIn(self.elder_id, elder_ids)

        # 2. Unlinked caregiver cannot see Krishnan's alerts
        res_unlinked = self.client.get(
            "/api/caregiver/emergency-alerts",
            headers={"Authorization": f"Bearer {self.unlinked_cg_token}"},
        )
        self.assertEqual(res_unlinked.status_code, 200)
        unlinked_alerts = res_unlinked.json()["alerts"]
        unlinked_elder_ids = [a["elder_id"] for a in unlinked_alerts]
        self.assertNotIn(self.elder_id, unlinked_elder_ids)

    def test_05_caregiver_acknowledge_and_resolve_lifecycle(self):
        """Caregiver acknowledges and resolves the emergency alert with audit timestamp and notes."""
        # Fetch latest active alert ID
        res_list = self.client.get(
            "/api/caregiver/emergency-alerts?status=active",
            headers={"Authorization": f"Bearer {self.caregiver_token}"},
        )
        alerts = res_list.json()["alerts"]
        self.assertGreater(len(alerts), 0)
        target_alert_id = alerts[0]["id"]

        # 1. Unlinked caregiver trying to acknowledge -> 403 Forbidden
        res_unauth = self.client.post(
            f"/api/caregiver/emergency-alerts/{target_alert_id}/acknowledge",
            headers={"Authorization": f"Bearer {self.unlinked_cg_token}"},
            json={"notes": "Intruder attempt"},
        )
        self.assertEqual(res_unauth.status_code, 403)

        # 2. Authorized caregiver acknowledges alert
        res_ack = self.client.post(
            f"/api/caregiver/emergency-alerts/{target_alert_id}/acknowledge",
            headers={"Authorization": f"Bearer {self.caregiver_token}"},
            json={"notes": "ആശുപത്രിയിലേക്ക് പുറപ്പെട്ടു (Heading to hospital)"},
        )
        self.assertEqual(res_ack.status_code, 200)
        ack_data = res_ack.json()["alert"]
        self.assertEqual(ack_data["status"], "acknowledged")
        self.assertEqual(ack_data["acknowledged_by"], "Nurse Devika")
        self.assertIsNotNone(ack_data["acknowledged_at"])

        # 3. Authorized caregiver resolves alert
        res_res = self.client.post(
            f"/api/caregiver/emergency-alerts/{target_alert_id}/resolve",
            headers={"Authorization": f"Bearer {self.caregiver_token}"},
            json={"resolution_notes": "ഡോക്ടർ പരിശോധിച്ചു, നില തൃപ്തികരം (Checked by doctor, stable)"},
        )
        self.assertEqual(res_res.status_code, 200)
        res_data = res_res.json()["alert"]
        self.assertEqual(res_data["status"], "resolved")
        self.assertEqual(res_data["resolved_by"], "Nurse Devika")
        self.assertIsNotNone(res_data["resolved_at"])

    def test_06_elder_can_cancel_accidental_alert(self):
        """Elder can cancel an alert if pressed by mistake."""
        cancel_elder_id = "test_elder_cancel_003"
        cancel_elder = ElderInDB(
            elder_id=cancel_elder_id,
            login_identifier="cancel_elder",
            name="Vamanan",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code="CARE-CANC",
            caregiver_name="Nurse Devika",
            emergency_contact="+91 9447112233",
            gender="male",
            age=81,
        )
        self.db.save_elder(cancel_elder)
        c_token = create_access_token(cancel_elder_id, "cancel_elder", "Vamanan")

        # Trigger SOS
        res_trig = self.client.post(
            "/api/emergency/sos",
            headers={"Authorization": f"Bearer {c_token}"},
            json={"elder_id": cancel_elder_id, "notes": "Mistake click"},
        )
        alert_id = res_trig.json()["alert"]["id"]

        # Cancel SOS
        res_cancel = self.client.post(
            f"/api/emergency/alerts/{alert_id}/cancel",
            headers={"Authorization": f"Bearer {c_token}"},
        )
        self.assertEqual(res_cancel.status_code, 200)
        self.assertEqual(res_cancel.json()["alert"]["status"], "cancelled")

    def test_07_unauthenticated_sos_rejected(self):
        """POST /api/emergency/sos must reject unauthenticated requests to prevent elder_id spoofing."""
        res = self.client.post(
            "/api/emergency/sos",
            json={"elder_id": self.elder_id, "notes": "Spoofed SOS"},
        )
        self.assertEqual(res.status_code, 401)

    def test_08_esp32_device_registration_auth_and_caregiver_visibility(self):
        """Caregiver registers an ESP32 device, device triggers SOS, and alert appears on caregiver dashboard."""
        hw_elder_id = f"test_elder_esp32_{secrets.token_hex(4)}"
        hw_elder = ElderInDB(
            elder_id=hw_elder_id,
            login_identifier=f"hw_elder_{secrets.token_hex(3)}",
            name="Gopalan Nair",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code=f"CARE-{secrets.token_hex(2).upper()}",
            caregiver_name="Nurse Devika",
            emergency_contact="+91 9847999888",
            gender="male",
            age=82,
        )
        self.db.save_elder(hw_elder)
        self.db.link_caregiver_to_elder(self.caregiver_id, hw_elder_id)

        # Unlinked caregiver cannot register a device for this elder
        res_unauth = self.client.post(
            "/api/emergency/devices/register",
            headers={"Authorization": f"Bearer {self.unlinked_cg_token}"},
            json={"elder_id": hw_elder_id, "device_name": "Rogue Button"},
        )
        self.assertEqual(res_unauth.status_code, 403)

        # Linked caregiver registers the ESP32 device
        res_reg = self.client.post(
            "/api/emergency/devices/register",
            headers={"Authorization": f"Bearer {self.caregiver_token}"},
            json={"elder_id": hw_elder_id, "device_name": "Bedside ESP32 Button"},
        )
        self.assertEqual(res_reg.status_code, 201, res_reg.text)
        reg_data = res_reg.json()
        self.assertTrue(reg_data["ok"])
        device_id = reg_data["device"]["device_id"]
        device_token = reg_data["device_token"]
        self.assertTrue(device_token.startswith("ec_dev_"))

        # Device cannot spoof a different elder_id
        res_spoof = self.client.post(
            "/api/emergency/sos",
            headers={"Authorization": f"Bearer {device_token}"},
            json={
                "elder_id": self.elder_id,
                "location": None,
                "notes": "Physical SOS button pressed (ESP32)",
                "client_timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )
        self.assertEqual(res_spoof.status_code, 403)

        # Device triggers SOS for its assigned elder
        now_iso = datetime.now(timezone.utc).isoformat()
        res_sos = self.client.post(
            "/api/emergency/sos",
            headers={"Authorization": f"Bearer {device_token}"},
            json={
                "elder_id": hw_elder_id,
                "location": None,
                "notes": "Physical SOS button pressed (ESP32)",
                "client_timestamp": now_iso,
            },
        )
        self.assertEqual(res_sos.status_code, 201, res_sos.text)
        sos_data = res_sos.json()
        self.assertTrue(sos_data["ok"])
        self.assertFalse(sos_data["is_duplicate"])
        self.assertEqual(sos_data["alert"]["elder_id"], hw_elder_id)
        self.assertEqual(sos_data["alert"]["status"], "active")

        # Retry within 60s returns existing active alert without creating duplicate
        res_retry = self.client.post(
            "/api/emergency/sos",
            headers={"Authorization": f"Bearer {device_token}"},
            json={
                "elder_id": hw_elder_id,
                "location": None,
                "notes": "Physical SOS button pressed (ESP32)",
                "client_timestamp": now_iso,
            },
        )
        self.assertEqual(res_retry.status_code, 201)
        self.assertTrue(res_retry.json()["is_duplicate"])

        # Linked caregiver sees the physical SOS alert in caregiver dashboard endpoint
        res_cg = self.client.get(
            "/api/caregiver/emergency-alerts?status=active",
            headers={"Authorization": f"Bearer {self.caregiver_token}"},
        )
        self.assertEqual(res_cg.status_code, 200)
        matching = [a for a in res_cg.json()["alerts"] if a["elder_id"] == hw_elder_id]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["notes"], "Physical SOS button pressed (ESP32)")

        # Listing devices does not expose token_hash or device_token
        res_list = self.client.get(
            f"/api/emergency/devices?elder_id={hw_elder_id}",
            headers={"Authorization": f"Bearer {self.caregiver_token}"},
        )
        self.assertEqual(res_list.status_code, 200)
        self.assertEqual(res_list.json()["count"], 1)
        self.assertNotIn("token_hash", res_list.json()["devices"][0])

        # Revoking device blocks subsequent SOS calls
        res_rev = self.client.delete(
            f"/api/emergency/devices/{device_id}",
            headers={"Authorization": f"Bearer {self.caregiver_token}"},
        )
        self.assertEqual(res_rev.status_code, 200)
        self.assertFalse(res_rev.json()["device"]["is_active"])

        res_after_rev = self.client.post(
            "/api/emergency/sos",
            headers={"Authorization": f"Bearer {device_token}"},
            json={
                "elder_id": hw_elder_id,
                "location": None,
                "notes": "Physical SOS button pressed (ESP32)",
                "client_timestamp": None,
            },
        )
        self.assertEqual(res_after_rev.status_code, 401)


if __name__ == "__main__":
    unittest.main()
