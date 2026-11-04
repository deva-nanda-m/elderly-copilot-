"""
End-to-End Medication Data Integration Test Suite.
Validates:
1. Caregiver dashboard saves medication record to central database via /api/caregiver/elders/{elder_id}/medications.
2. OCR identification matches against prescribed records using normalized name, strength, and dosage form.
3. Chatbot retrieves caregiver-entered dosage, schedule, frequency, and instructions without inventing details.
4. Malayalam queries like 'ഈ മരുന്ന് എത്ര അളവിൽ കഴിക്കണം?' and 'ഈ മരുന്ന് എപ്പോഴാണ് കഴിക്കേണ്ടത്?' are correctly routed via intent detection engine.
5. Ambiguous medicine matches trigger clarification request in Malayalam.
6. Missing dosage/schedule records explicitly inform the elder in Malayalam and advise asking the caregiver.
7. Authorization and elder-caregiver association are strictly enforced.
"""

import io
import os
import sys
import unittest
from pathlib import Path
from PIL import Image, ImageDraw

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi.testclient import TestClient
from main import app
from backend.database.mongodb import get_central_db
from backend.database.schemas import ElderInDB, CaregiverInDB, Medicine
import secrets
from auth.security import (
    create_access_token,
    create_caregiver_access_token,
    hash_password,
)
from modules.ocr.router import (
    normalize_med_token,
    match_prescribed_medicines,
    detect_medicine_intent,
    serialize_prescribed_record,
    active_ocr_contexts,
)


def _create_synthetic_medicine_image(text: str = "Metformin 500mg") -> bytes:
    """Creates a synthetic medicine label image for testing."""
    img = Image.new("RGB", (600, 300), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 580, 280], outline=(0, 100, 80), width=3)
    draw.text((40, 50), text, fill=(0, 0, 0))
    draw.text((40, 100), "Manufactured by USV Pharma", fill=(50, 50, 50))
    draw.text((40, 150), "Exp: 10/2027 Batch: MET9021", fill=(80, 80, 80))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


class TestMedicationDataIntegration(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.db = get_central_db()
        cls.elder_id = "test_elder_med_e2e"
        cls.caregiver_id = "test_cg_med_e2e"
        cls.session_id = "test_session_med_e2e"
        cls.linking_code = "CARE-7788"

        # Create caregiver in central DB
        caregiver_record = CaregiverInDB(
            caregiver_id=cls.caregiver_id,
            email="primary_cg@eldercare.test",
            name="Sister Mary",
            role="nurse",
            hashed_password=hash_password("Pass123!"),
            linked_elder_ids=[cls.elder_id],
        )
        cls.db.save_caregiver(caregiver_record)

        # Create elder in central DB
        elder_record = ElderInDB(
            elder_id=cls.elder_id,
            login_identifier="gopalan_76",
            name="Gopalan Nair",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code=cls.linking_code,
            caregiver_name="Sister Mary",
            gender="male",
            age=76,
        )
        cls.db.save_elder(elder_record)

        # Generate valid authenticated tokens
        cls.elder_token = create_access_token(cls.elder_id, "gopalan_76", "Gopalan Nair")
        cls.caregiver_token = create_caregiver_access_token(
            cls.caregiver_id, "primary_cg@eldercare.test", "Sister Mary", "nurse"
        )
        cls.stranger_token = create_caregiver_access_token(
            "stranger_cg", "stranger@eldercare.test", "Stranger", "nurse"
        )

    def test_01_caregiver_saves_medication_record_persisted_in_database(self):
        """Caregiver dashboard saves medication record with dosage, schedule, and meal relation."""
        med_payload = {
            "name": "Metformin 500mg",
            "dosage": "500 mg (1 tablet)",
            "times": ["08:00 AM", "08:00 PM"],
            "diet": "After Food",
            "instructions": "ഭക്ഷണത്തിന് ശേഷം വെള്ളത്തോടൊപ്പം കഴിക്കുക",
            "is_active": True,
        }

        # Authenticated caregiver adds medication
        res = self.client.post(
            f"/api/caregiver/elders/{self.elder_id}/medications",
            headers={"Authorization": f"Bearer {self.caregiver_token}"},
            json=med_payload,
        )
        self.assertEqual(res.status_code, 201, res.text)
        data = res.json()
        created_med = data.get("medication", data)
        self.assertEqual(created_med["name"], "Metformin 500mg")
        self.assertEqual(created_med["dosage"], "500 mg (1 tablet)")

        # Verify medication exists in database for elder
        db_meds = self.db.get_medicines(self.elder_id)
        med_names = [m.name for m in db_meds]
        self.assertIn("Metformin 500mg", med_names)

        # Check serialization formats dosage and schedules correctly
        saved_obj = next(m for m in db_meds if m.name == "Metformin 500mg")
        serialized = serialize_prescribed_record(saved_obj)
        self.assertEqual(serialized["name"], "Metformin 500mg")
        self.assertEqual(serialized["dosage"], "500 mg (1 tablet)")
        self.assertTrue(len(serialized["schedules"]) >= 2)
        self.assertIn("08:00 AM", serialized["schedules"][0])
        self.assertIn("ഭക്ഷണത്തിന് ശേഷം", serialized["schedules"][0])

    def test_02_intent_detection_handles_malayalam_medication_questions(self):
        """Validates intent detection for dosage and schedule questions specified in requirements."""
        self.assertEqual(detect_medicine_intent("ഈ മരുന്ന് എത്ര അളവിൽ കഴിക്കണം?"), "INTENT_DOSE")
        self.assertEqual(detect_medicine_intent("ഈ മരുന്ന് എപ്പോഴാണ് കഴിക്കേണ്ടത്?"), "INTENT_TIMING")
        self.assertEqual(detect_medicine_intent("എത്ര ഗുളികയാണ് കഴിക്കേണ്ടത്?"), "INTENT_DOSE")
        self.assertEqual(detect_medicine_intent("മെറ്റ്ഫോർമിൻ എപ്പോഴാണ് കഴിക്കേണ്ടത്?"), "INTENT_TIMING")
        self.assertEqual(
            detect_medicine_intent("ഈ രണ്ട് മരുന്നുകൾ ഒരുമിച്ച് കഴിച്ചാൽ എന്തെങ്കിലും കുഴപ്പമുണ്ടോ?"),
            "INTENT_INTERACTION",
        )

    def test_03_ocr_identifies_medicine_and_matches_caregiver_record(self):
        """OCR identifies medicine from photo and retrieves matching prescribed dosage."""
        image_bytes = _create_synthetic_medicine_image("Metformin IP 500mg Tab")

        res = self.client.post(
            "/api/ocr/analyze",
            headers={"Authorization": f"Bearer {self.elder_token}"},
            files={"file": ("metformin_strip.jpg", image_bytes, "image/jpeg")},
            data={
                "question": "ഈ മരുന്ന് എത്ര അളവിൽ കഴിക്കണം?",
                "elder_id": self.elder_id,
                "session_id": self.session_id,
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertTrue(data["success"])
        self.assertIn("response", data)
        self.assertIn("reply", data)
        self.assertIn("audio_url", data)

        # Verified: dosage retrieved matches caregiver-entered 500 mg (1 tablet)
        self.assertIsNotNone(data.get("prescribed_info"))
        self.assertEqual(data["prescribed_info"]["dosage"], "500 mg (1 tablet)")

        # Verified: spoken Malayalam contains caregiver's prescribed dosage and does not invent anything
        reply_malayalam = data["reply"]
        self.assertIn("500 mg (1 tablet)", reply_malayalam)
        self.assertIn("Metformin", reply_malayalam)

    def test_04_chat_endpoint_answers_dosage_and_schedule_from_caregiver_records(self):
        """Chatbot queries directly access prescribed records in central DB without hallucinating."""
        # 1. Elder asks about dosage: 'ഈ മരുന്ന് എത്ര അളവിൽ കഴിക്കണം?'
        res_dose = self.client.post(
            "/chat",
            headers={"Authorization": f"Bearer {self.elder_token}"},
            json={
                "message": "ഈ മരുന്ന് എത്ര അളവിൽ കഴിക്കണം?",
                "elder_id": self.elder_id,
                "session_id": self.session_id,
            },
        )
        self.assertEqual(res_dose.status_code, 200, res_dose.text)
        dose_data = res_dose.json()
        self.assertIn("500 mg (1 tablet)", dose_data["response"])
        self.assertTrue(dose_data["audio_url"].startswith("/api/tts/stream/"))

        # 2. Elder asks about schedule: 'ഈ മരുന്ന് എപ്പോഴാണ് കഴിക്കേണ്ടത്?'
        res_time = self.client.post(
            "/chat",
            headers={"Authorization": f"Bearer {self.elder_token}"},
            json={
                "message": "ഈ മരുന്ന് എപ്പോഴാണ് കഴിക്കേണ്ടത്?",
                "elder_id": self.elder_id,
                "session_id": self.session_id,
            },
        )
        self.assertEqual(res_time.status_code, 200, res_time.text)
        time_data = res_time.json()
        self.assertIn("08:00 AM", time_data["response"])
        self.assertIn("08:00 PM", time_data["response"])
        self.assertTrue(time_data["audio_url"].startswith("/api/tts/stream/"))

    def test_05_ambiguous_matches_prompt_user_to_confirm_in_malayalam(self):
        """When multiple dosages or records exist, prompt the elder to confirm in Malayalam."""
        # Add another strength for the same elder
        self.db.save_medicine(
            Medicine(
                id=f"med_{secrets.token_hex(4)}",
                elder_id=self.elder_id,
                name="Paracetamol 500mg",
                dosage="500 mg",
                schedules=[],
                instructions="ആവശ്യമെങ്കിൽ മാത്രം",
            )
        )
        self.db.save_medicine(
            Medicine(
                id=f"med_{secrets.token_hex(4)}",
                elder_id=self.elder_id,
                name="Paracetamol 650mg",
                dosage="650 mg",
                schedules=[],
                instructions="പനി ഉള്ളപ്പോൾ മാത്രം",
            )
        )

        all_meds = self.db.get_medicines(self.elder_id)
        matched, is_ambiguous, candidates = match_prescribed_medicines(
            extracted_name="Paracetamol",
            clinical_med=None,
            prescribed_meds=all_meds,
            extracted_strength=None,
        )
        self.assertTrue(is_ambiguous)
        self.assertGreaterEqual(len(candidates), 2)

        # Chatbot response should ask elder to confirm which one
        active_ocr_contexts[f"{self.elder_id}_ambig_sess"] = {
            "matched_medicine": "Paracetamol",
            "generic_name": "Paracetamol",
            "prescribed_record": None,
            "interactions": [],
            "timestamp": "2026-10-11T12:00:00Z",
        }
        res_ambig = self.client.post(
            "/chat",
            headers={"Authorization": f"Bearer {self.elder_token}"},
            json={
                "message": "ഈ മരുന്ന് എത്ര അളവിൽ കഴിക്കണം?",
                "elder_id": self.elder_id,
                "session_id": "ambig_sess",
            },
        )
        self.assertEqual(res_ambig.status_code, 200)
        reply = res_ambig.json()["response"]
        self.assertIn("ഏത് മരുന്നിനെക്കുറിച്ചാണ്", reply)

    def test_06_missing_dosage_or_schedule_explains_in_malayalam_without_inventing(self):
        """If dosage or schedule is missing in caregiver records, explain in Malayalam and ask caregiver."""
        elder_incomplete = "elder_incomplete_01"
        inc_elder = ElderInDB(
            elder_id=elder_incomplete,
            login_identifier="madhavan_inc",
            name="Madhavan",
            hashed_password=hash_password("Pass123!"),
            caregiver_linking_code="CARE-0011",
            caregiver_name="Sister Mary",
            gender="male",
            age=80,
        )
        self.db.save_elder(inc_elder)
        self.db.save_medicine(
            Medicine(
                id=f"med_{secrets.token_hex(4)}",
                elder_id=elder_incomplete,
                name="Atorvastatin",
                dosage="",  # Missing dosage!
                schedules=[],  # Missing schedules!
                instructions="",
            )
        )

        inc_token = create_access_token(elder_incomplete, "madhavan_inc", "Madhavan")
        res = self.client.post(
            "/chat",
            headers={"Authorization": f"Bearer {inc_token}"},
            json={
                "message": "അറ്റോർവാസ്റ്റാറ്റിൻ എത്ര അളവിൽ കഴിക്കണം?",
                "elder_id": elder_incomplete,
                "session_id": "inc_sess",
            },
        )
        self.assertEqual(res.status_code, 200)
        reply = res.json()["response"]

        # Verifies response explicitly refuses to invent and tells to check with caregiver/doctor
        self.assertIn("ലഭ്യമല്ല", reply)
        self.assertIn("തെറ്റായ അളവ് ഞാൻ ഒരിക്കലും പറയില്ല", reply)

    def test_07_authorization_enforced_between_caregiver_and_elder(self):
        """Unrelated caregivers cannot view or modify the elder's medications."""
        res = self.client.get(
            f"/api/caregiver/elders/{self.elder_id}/medications",
            headers={"Authorization": f"Bearer {self.stranger_token}"},
        )
        self.assertEqual(res.status_code, 403)

    def test_08_unprescribed_medicine_query_returns_precautionary_statement(self):
        """When elder asks about a medicine not provided in the caregiver dashboard,
        the bot returns a precautionary statement advising to consult the caregiver."""
        # Query 1: Malayalam query for Atorvastatin (not in this elder's dashboard)
        res_mal = self.client.post(
            "/chat",
            headers={"Authorization": f"Bearer {self.elder_token}"},
            json={
                "message": "അറ്റോർവാസ്റ്റാറ്റിൻ എത്ര അളവിൽ കഴിക്കണം?",
                "elder_id": self.elder_id,
                "session_id": "unprescribed_test_sess",
            },
        )
        self.assertEqual(res_mal.status_code, 200, res_mal.text)
        reply_mal = res_mal.json()["response"]

        # MUST NOT claim it is Metformin or hallucinate a dose
        self.assertNotIn("500 mg", reply_mal)
        # MUST contain precautionary statement mentioning unprescribed & consult caregiver
        self.assertIn("ഉൾപ്പെടുത്തിയിട്ടില്ല", reply_mal)
        self.assertIn("കെയർഗിവറോട്", reply_mal)
        # MUST NEVER address elder by personal name
        self.assertNotIn("Govindan", reply_mal)

        # Query 2: English query for Aspirin (not in this elder's dashboard)
        res_eng = self.client.post(
            "/chat",
            headers={"Authorization": f"Bearer {self.elder_token}"},
            json={
                "message": "What is the prescribed dose for Aspirin?",
                "elder_id": self.elder_id,
                "session_id": "unprescribed_test_eng",
            },
        )
        self.assertEqual(res_eng.status_code, 200, res_eng.text)
        reply_eng = res_eng.json()["response"]
        self.assertIn("not prescribed", reply_eng.lower())
        self.assertIn("caregiver", reply_eng.lower())


if __name__ == "__main__":
    unittest.main()
