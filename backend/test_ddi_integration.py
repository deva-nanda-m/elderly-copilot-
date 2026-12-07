"""
Comprehensive Test Suite for Drug-Drug Interaction (DDI) Service & Chat Integration.

Covers all Phase 6 scenarios:
1. New medicine with a known interaction
2. Medicine with multiple known interactions
3. Recognized medicine with no interaction record
4. Unknown or misspelled medicine (plus unclear/ambiguous names)
5. Elder with multiple current medicines
6. Elder with no recorded medicines
7. Unavailable or corrupted DDI database (and unavailable medication list)
8. Normal conversation that must NOT trigger DDI checking
9. Malayalam response generation and TTS audio streaming
Plus read-only preservation check for database/ddi.db.
"""

import hashlib
import os
import secrets
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi.testclient import TestClient

import main as app_main
from auth.security import create_access_token, hash_password
from database.mongodb import get_central_db
from database.schemas import ElderInDB, Medicine
from modules.ddi_service import (
    DEFAULT_DDI_DB_PATH,
    check_interactions,
    evaluate_interaction_query,
    extract_medicine_from_interaction_query,
    normalize_medicine_name,
)
from modules.ocr.router import detect_medicine_intent


def _fake_gemini_response(text: str):
    return SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(
                    parts=[SimpleNamespace(thought=False, text=text)]
                )
            )
        ],
        text=text,
    )


class TestDDIServiceAndChatIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app_main.app)
        cls.db = get_central_db()

        cls.elder_warfarin_id = f"test_ddi_warf_{secrets.token_hex(4)}"
        cls.elder_multi_int_id = f"test_ddi_multi_int_{secrets.token_hex(4)}"
        cls.elder_multi_meds_id = f"test_ddi_multi_meds_{secrets.token_hex(4)}"
        cls.elder_no_meds_id = f"test_ddi_nomeds_{secrets.token_hex(4)}"

        for eid, login, name, gender in [
            (cls.elder_warfarin_id, f"warf_{secrets.token_hex(3)}", "Test Elder Warfarin", "male"),
            (cls.elder_multi_int_id, f"mint_{secrets.token_hex(3)}", "Test Elder MultiInt", "female"),
            (cls.elder_multi_meds_id, f"mmed_{secrets.token_hex(3)}", "Test Elder MultiMeds", "male"),
            (cls.elder_no_meds_id, f"nmed_{secrets.token_hex(3)}", "Test Elder NoMeds", "female"),
        ]:
            cls.db.save_elder(
                ElderInDB(
                    elder_id=eid,
                    login_identifier=login,
                    name=name,
                    hashed_password=hash_password("Pass123!"),
                    caregiver_linking_code=f"CARE-{secrets.token_hex(3).upper()}",
                    caregiver_name="Caregiver Test",
                    gender=gender,
                    age=74,
                )
            )

        # Elder 1: Warfarin Sodium 5mg
        cls.db.save_medicine(
            Medicine(
                id=f"med_{secrets.token_hex(4)}",
                elder_id=cls.elder_warfarin_id,
                name="Warfarin Sodium 5mg Tablet",
                dosage="5 mg",
                schedules=[],
            )
        )

        # Elder 2: Ibuprofen + Ecosprin (Aspirin) -> multiple interactions with Warfarin
        cls.db.save_medicine(
            Medicine(
                id=f"med_{secrets.token_hex(4)}",
                elder_id=cls.elder_multi_int_id,
                name="Brufen 400mg",
                dosage="400 mg",
                schedules=[],
            )
        )
        cls.db.save_medicine(
            Medicine(
                id=f"med_{secrets.token_hex(4)}",
                elder_id=cls.elder_multi_int_id,
                name="Ecosprin 75mg",
                dosage="75 mg",
                schedules=[],
            )
        )

        # Elder 3: Multiple current medicines (Amlodipine, Atorvastatin, Metformin)
        for m_name, m_dose in [
            ("Amlodipine 5mg", "5 mg"),
            ("Atorvastatin 10mg", "10 mg"),
            ("Metformin Hydrochloride 500mg", "500 mg"),
        ]:
            cls.db.save_medicine(
                Medicine(
                    id=f"med_{secrets.token_hex(4)}",
                    elder_id=cls.elder_multi_meds_id,
                    name=m_name,
                    dosage=m_dose,
                    schedules=[],
                )
            )

        cls.tokens = {
            eid: create_access_token(eid, eid, eid)
            for eid in (
                cls.elder_warfarin_id,
                cls.elder_multi_int_id,
                cls.elder_multi_meds_id,
                cls.elder_no_meds_id,
            )
        }
        cls._sentiment_patcher = patch.object(
            app_main, "_analyze_utterance_in_background", new=AsyncMock(return_value=None)
        )
        cls._sentiment_patcher.start()

    @classmethod
    def tearDownClass(cls):
        cls._sentiment_patcher.stop()

    def test_00_normalization_and_existing_db_read_only_intact(self):
        """Verifies medicine normalization and that existing ddi.db is intact."""
        self.assertEqual(normalize_medicine_name("Warfarin Sodium 5mg Tablet"), "warfarin")
        self.assertEqual(normalize_medicine_name("Brufen 400 mg"), "ibuprofen")
        self.assertEqual(normalize_medicine_name("Ecosprin 75mg"), "aspirin")
        self.assertEqual(normalize_medicine_name("Tylenol 500mg"), "paracetamol")
        self.assertEqual(normalize_medicine_name("ഐബുപ്രോഫെൻ"), "ibuprofen")

        self.assertTrue(DEFAULT_DDI_DB_PATH.exists())
        conn = sqlite3.connect(f"file:{DEFAULT_DDI_DB_PATH.as_posix()}?mode=ro", uri=True)
        count = conn.execute("SELECT COUNT(*) FROM drug_interactions").fetchone()[0]
        conn.close()
        self.assertEqual(count, 4)

    def test_01_new_medicine_with_known_interaction(self):
        """Test 1: New medicine (Ibuprofen) with known interaction against Warfarin."""
        captured_prompts = []

        def fake_generate(model, contents, config):
            captured_prompts.append(contents[0].parts[0].text)
            return _fake_gemini_response(
                "ശ്രദ്ധിക്കണേ അപ്പൂപ്പാ! Ibuprofen ഉം നിങ്ങൾ കഴിക്കുന്ന Warfarin Sodium 5mg Tablet ഉം ഒരുമിച്ച് കഴിക്കുമ്പോൾ High തീവ്രതയുള്ള ഇടപെടൽ ഉണ്ടാകാൻ സാധ്യതയുണ്ട്. രക്തസ്രാവത്തിനുള്ള സാധ്യത കൂടാം, അതിനാൽ ഡോക്ടറോടോ ഫാർമസിസ്റ്റിനോടോ ചോദിക്കാതെ ഇത് തുടങ്ങരുത്."
            )

        with patch.object(app_main.client.models, "generate_content", side_effect=fake_generate):
            with patch.object(app_main, "_generate_tts_audio", new=AsyncMock(return_value=b"ID3_FAKE_MP3")):
                res = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_warfarin_id]}"},
                    json={
                        "message": "Can I take Ibuprofen with my current medicines?",
                        "elder_id": self.elder_warfarin_id,
                        "session_id": "ddi_t1",
                    },
                )

        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(captured_prompts, "Gemini should receive verified DDI context")
        ctx = captured_prompts[0]
        self.assertIn("Status: interaction_found", ctx)
        self.assertIn("Severity: High", ctx)
        self.assertIn("Increased bleeding risk", ctx)
        reply = res.json()["response"]
        self.assertIn("High", reply)
        self.assertIn("ഡോക്ട", reply)

    def test_02_medicine_with_multiple_known_interactions(self):
        """Test 2: Medicine (Warfarin) interacting with multiple current medicines (Brufen + Ecosprin)."""
        res_service = evaluate_interaction_query(
            queried_medicine="Warfarin",
            existing_medicines=["Brufen 400mg", "Ecosprin 75mg"],
            meds_available=True,
        )
        self.assertEqual(res_service.status, "interaction_found")
        self.assertEqual(len(res_service.interactions), 2)
        matched_meds = {it["matched_current_medicine"] for it in res_service.interactions}
        self.assertEqual(matched_meds, {"Brufen 400mg", "Ecosprin 75mg"})

        captured_prompts = []

        def fake_generate(model, contents, config):
            captured_prompts.append(contents[0].parts[0].text)
            return _fake_gemini_response(
                "ശ്രദ്ധിക്കണേ അമ്മൂമ്മേ! Warfarin നിങ്ങൾ കഴിക്കുന്ന Brufen 400mg ഉം Ecosprin 75mg ഉം ആയി High തീവ്രതയുള്ള ഇടപെടൽ ഉണ്ടാക്കാം. ഡോക്ടറോട് ചോദിക്കാതെ ഇത് കഴിക്കരുത്."
            )

        with patch.object(app_main.client.models, "generate_content", side_effect=fake_generate):
            with patch.object(app_main, "_generate_tts_audio", new=AsyncMock(return_value=b"ID3_FAKE_MP3")):
                res = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_multi_int_id]}"},
                    json={
                        "message": "Can I take Warfarin with my medicines?",
                        "elder_id": self.elder_multi_int_id,
                        "session_id": "ddi_t2",
                    },
                )

        self.assertEqual(res.status_code, 200, res.text)
        self.assertIn("Brufen 400mg", captured_prompts[0])
        self.assertIn("Ecosprin 75mg", captured_prompts[0])
        self.assertIn("Brufen 400mg", res.json()["response"])
        self.assertIn("Ecosprin 75mg", res.json()["response"])

    def test_03_medicine_with_no_interaction_record(self):
        """Test 3: Recognized medicine (Paracetamol) with no interaction record must not claim complete safety."""
        # Test deterministic fallback when Gemini fails too
        with patch.object(app_main.client.models, "generate_content", side_effect=RuntimeError("offline")):
            with patch.object(app_main, "_generate_tts_audio", new=AsyncMock(return_value=b"ID3_FAKE_MP3")):
                res = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_warfarin_id]}"},
                    json={
                        "message": "Can I take Paracetamol with my current medicines?",
                        "elder_id": self.elder_warfarin_id,
                        "session_id": "ddi_t3",
                    },
                )

        self.assertEqual(res.status_code, 200, res.text)
        reply = res.json()["response"].lower()
        self.assertIn("no known interaction", reply)
        self.assertIn("does not mean the combination is completely safe", reply)
        self.assertIn("doctor or pharmacist", reply)

    def test_04_unknown_misspelled_and_unclear_medicine(self):
        """Test 4: Unknown or misspelled medicine asks for clarification without pretending safe."""
        # Misspelled medicine ("Ibuprofn")
        misspelled = evaluate_interaction_query(
            queried_medicine="Ibuprofn",
            existing_medicines=["Warfarin"],
            meds_available=True,
        )
        self.assertEqual(misspelled.status, "unknown_medicine")
        self.assertIn("Ibuprofen", misspelled.suggestions)

        # Completely unknown medicine via /chat
        with patch.object(app_main.client.models, "generate_content", side_effect=RuntimeError("offline")):
            with patch.object(app_main, "_generate_tts_audio", new=AsyncMock(return_value=b"ID3_FAKE_MP3")):
                res = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_warfarin_id]}"},
                    json={
                        "message": "Can I take Zyxamed with my current medicines?",
                        "elder_id": self.elder_warfarin_id,
                        "session_id": "ddi_t4",
                    },
                )

        self.assertEqual(res.status_code, 200, res.text)
        reply = res.json()["response"].lower()
        self.assertIn("could not recognize", reply)
        self.assertNotIn("no known interaction", reply)
        self.assertIn("doctor or pharmacist", reply)

        # Ambiguous medicine term
        q_med, is_ambig, cands = extract_medicine_from_interaction_query(
            "Can I take a painkiller with my medicines?",
            existing_medicines=["Warfarin"],
        )
        self.assertTrue(is_ambig)
        self.assertIn("painkiller", cands)

    def test_05_elder_with_multiple_current_medicines(self):
        """Test 5: Elder with multiple meds (Amlodipine, Atorvastatin, Metformin) checked against Cimetidine."""
        with patch.object(app_main.client.models, "generate_content", side_effect=RuntimeError("offline")):
            with patch.object(app_main, "_generate_tts_audio", new=AsyncMock(return_value=b"ID3_FAKE_MP3")):
                res = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_multi_meds_id]}"},
                    json={
                        "message": "Can I take Cimetidine with my current medicines?",
                        "elder_id": self.elder_multi_meds_id,
                        "session_id": "ddi_t5",
                    },
                )

        self.assertEqual(res.status_code, 200, res.text)
        reply = res.json()["response"]
        self.assertIn("Metformin Hydrochloride 500mg", reply)
        self.assertIn("Moderate", reply)
        self.assertIn("doctor or pharmacist", reply.lower())

    def test_06_elder_with_no_recorded_medicines(self):
        """Test 6: Elder with no recorded medicines does not claim check was completed."""
        with patch.object(app_main.client.models, "generate_content", side_effect=RuntimeError("offline")):
            with patch.object(app_main, "_generate_tts_audio", new=AsyncMock(return_value=b"ID3_FAKE_MP3")):
                res = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_no_meds_id]}"},
                    json={
                        "message": "Can I take Ibuprofen with my current medicines?",
                        "elder_id": self.elder_no_meds_id,
                        "session_id": "ddi_t6",
                    },
                )

        self.assertEqual(res.status_code, 200, res.text)
        reply = res.json()["response"].lower()
        self.assertIn("no current medicines are recorded", reply)
        self.assertNotIn("no known interaction", reply)

    def test_07_unavailable_or_corrupted_ddi_database_and_unavailable_meds(self):
        """Test 7: Missing or corrupted DDI database returns explicit failure without claiming safe."""
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_db = Path(tmpdir) / "missing_ddi.db"
            res_missing = evaluate_interaction_query(
                queried_medicine="Ibuprofen",
                existing_medicines=["Warfarin"],
                db_path=missing_db,
            )
            self.assertEqual(res_missing.status, "db_error")

            corrupted_db = Path(tmpdir) / "corrupted_ddi.db"
            corrupted_db.write_bytes(b"NOT_A_VALID_SQLITE_FILE")
            res_corrupt = evaluate_interaction_query(
                queried_medicine="Ibuprofen",
                existing_medicines=["Warfarin"],
                db_path=corrupted_db,
            )
            self.assertEqual(res_corrupt.status, "db_error")

        # Simulate unavailable DDI DB in /chat
        with patch("modules.ddi_service.DEFAULT_DDI_DB_PATH", Path("nonexistent_dir/missing.db")):
            with patch.object(app_main.client.models, "generate_content", side_effect=RuntimeError("offline")):
                with patch.object(app_main, "_generate_tts_audio", new=AsyncMock(return_value=b"ID3_FAKE_MP3")):
                    res = self.client.post(
                        "/chat",
                        headers={"Authorization": f"Bearer {self.tokens[self.elder_warfarin_id]}"},
                        json={
                            "message": "Can I take Ibuprofen with my current medicines?",
                            "elder_id": self.elder_warfarin_id,
                            "session_id": "ddi_t7",
                        },
                    )
        self.assertEqual(res.status_code, 200, res.text)
        reply = res.json()["response"].lower()
        self.assertIn("could not complete the drug interaction check", reply)
        self.assertIn("doctor or pharmacist", reply)

        # Unavailable elder medication list
        res_unavail = evaluate_interaction_query(
            queried_medicine="Ibuprofen",
            existing_medicines=None,
            meds_available=False,
        )
        self.assertEqual(res_unavail.status, "meds_unavailable")

    def test_08_normal_conversation_does_not_trigger_ddi(self):
        """Test 8: Ordinary non-interaction conversation does not invoke DDI checking."""
        self.assertEqual(detect_medicine_intent("സുഖമാണോ കുഞ്ചു?"), "INTENT_GENERAL")
        self.assertEqual(detect_medicine_intent("How are you today?"), "INTENT_GENERAL")
        self.assertEqual(detect_medicine_intent("ഈ മരുന്ന് എത്ര അളവിൽ കഴിക്കണം?"), "INTENT_DOSE")

        with patch.object(app_main, "evaluate_interaction_query") as mock_eval:
            with patch.object(app_main.client.models, "generate_content", return_value=_fake_gemini_response("എനിക്ക് സുഖമാണ് അപ്പൂപ്പാ!")):
                with patch.object(app_main, "_generate_tts_audio", new=AsyncMock(return_value=b"ID3_FAKE_MP3")):
                    res = self.client.post(
                        "/chat",
                        headers={"Authorization": f"Bearer {self.tokens[self.elder_warfarin_id]}"},
                        json={
                            "message": "സുഖമാണോ കുഞ്ചു? ഇന്ന് നല്ല മഴയുണ്ടല്ലോ.",
                            "elder_id": self.elder_warfarin_id,
                            "session_id": "ddi_t8",
                        },
                    )
        self.assertEqual(res.status_code, 200, res.text)
        mock_eval.assert_not_called()

    def test_09_malayalam_response_and_tts_streaming(self):
        """Test 9: Malayalam interaction query produces Malayalam response and valid TTS audio stream."""
        mal_query = "എന്റെ മരുന്നുകളുടെ കൂടെ ഐബുപ്രോഫെൻ കഴിക്കാമോ?"
        self.assertEqual(detect_medicine_intent(mal_query), "INTENT_INTERACTION")

        with patch.object(app_main.client.models, "generate_content", side_effect=RuntimeError("offline")):
            with patch.object(app_main, "_fetch_single_chunk", new=AsyncMock(return_value=b"MP3DATA")):
                res = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_warfarin_id]}"},
                    json={
                        "message": mal_query,
                        "elder_id": self.elder_warfarin_id,
                        "session_id": "ddi_t9",
                    },
                )

        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        reply = data["response"]
        # Contains Malayalam characters and required warning/advice
        self.assertTrue(any("\u0d00" <= ch <= "\u0d7f" for ch in reply))
        self.assertIn("High", reply)
        self.assertIn("ഡോക്ട", reply)

        audio_url = data["audio_url"]
        self.assertTrue(audio_url.startswith("/api/tts/stream/"))
        tts_res = self.client.get(audio_url)
        self.assertEqual(tts_res.status_code, 200)
        self.assertEqual(tts_res.headers["content-type"], "audio/mpeg")
        self.assertGreater(len(tts_res.content), 0)

    def test_10_ddi_database_bytes_unchanged_from_backup(self):
        """Ensures database/ddi.db is byte-for-byte identical to database/ddi.db.backup."""
        backup_path = DEFAULT_DDI_DB_PATH.parent / "ddi.db.backup"
        if backup_path.exists():
            h1 = hashlib.sha256(DEFAULT_DDI_DB_PATH.read_bytes()).hexdigest()
            h2 = hashlib.sha256(backup_path.read_bytes()).hexdigest()
            self.assertEqual(h1, h2)

    def test_11_current_medicines_pairwise_conflict_and_malayalam_list_queries(self):
        """Test 11: Natural Malayalam list query and pairwise conflict check among current medicines."""
        self.assertEqual(
            detect_medicine_intent("ഞാൻ എന്തൊക്കെ മരുന്നാണ് കഴിക്കേണ്ടത് എന്ന് ഒന്ന്"),
            "INTENT_LIST",
        )
        self.assertEqual(
            detect_medicine_intent("ഞാൻ കഴിക്കുന്ന മരുന്നുകൾ തമ്മിൽ എന്തെങ്കിലും കോൺഫ്ലക്റ്റ് ഉണ്ടോ"),
            "INTENT_INTERACTION",
        )

        # Pairwise check on elder_multi_meds_id (Amlodipine, Atorvastatin, Metformin)
        with patch.object(app_main.client.models, "generate_content", side_effect=RuntimeError("offline")):
            with patch.object(app_main, "_generate_tts_audio", new=AsyncMock(return_value=b"ID3_FAKE_MP3")):
                r_list = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_multi_meds_id]}"},
                    json={
                        "message": "ഞാൻ എന്തൊക്കെ മരുന്നാണ് കഴിക്കേണ്ടത് എന്ന് ഒന്ന്",
                        "elder_id": self.elder_multi_meds_id,
                        "session_id": "ddi_t11_list",
                    },
                )
                self.assertEqual(r_list.status_code, 200, r_list.text)
                self.assertIn("Amlodipine", r_list.json()["response"])
                self.assertIn("Metformin", r_list.json()["response"])

                r_pair = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_multi_meds_id]}"},
                    json={
                        "message": "ഞാൻ കഴിക്കുന്ന മരുന്നുകൾ തമ്മിൽ എന്തെങ്കിലും കോൺഫ്ലക്റ്റ് ഉണ്ടോ",
                        "elder_id": self.elder_multi_meds_id,
                        "session_id": "ddi_t11_pair",
                    },
                )
                self.assertEqual(r_pair.status_code, 200, r_pair.text)
                pair_reply = r_pair.json()["response"]
                self.assertIn("Amlodipine", pair_reply)
                self.assertIn("Metformin", pair_reply)
                self.assertIn("ഡോക്ട", pair_reply)

                # Pairwise check on elder_multi_int_id (Ibuprofen + Ecosprin/Aspirin -> known interaction!)
                r_int_pair = self.client.post(
                    "/chat",
                    headers={"Authorization": f"Bearer {self.tokens[self.elder_multi_int_id]}"},
                    json={
                        "message": "ഞാൻ കഴിക്കുന്ന മരുന്നുകൾ തമ്മിൽ എന്തെങ്കിലും കോൺഫ്ലക്റ്റ് ഉണ്ടോ",
                        "elder_id": self.elder_multi_int_id,
                        "session_id": "ddi_t11_int_pair",
                    },
                )
                self.assertEqual(r_int_pair.status_code, 200, r_int_pair.text)
                self.assertIn("ഇടപെട", r_int_pair.json()["response"])


if __name__ == "__main__":
    unittest.main()

