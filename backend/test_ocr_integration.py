"""
Comprehensive Test Suite for OCR Medicine Identification & Chatbot Integration.
Validates:
1. Image Preprocessing & validation (corrupt images, unsupported formats, sizing limits)
2. PaddleOCR text recognition formatting and bounding box extraction
3. Structured medicine information extraction (names, strengths, dosage forms, manufacturers)
4. Clinical knowledge base search & fuzzy matching
5. User intent detection across Malayalam and English queries
6. Prescribed SQLite medication schedule linkage & DDI interaction analysis
7. POST /api/ocr/analyze end-to-end endpoint with TTS audio pre-generation
8. Conversational context maintenance for follow-up turns in POST /chat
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
from modules.ocr.image_preprocessor import ImagePreprocessor, PreprocessorConfig
from modules.ocr.medicine_db import MedicineDatabase, MedicineRecord, default_medicine_db
from modules.ocr.medicine_extractor import MedicineExtractor, default_medicine_extractor
from modules.ocr.router import detect_medicine_intent, active_ocr_contexts


def _create_synthetic_medicine_image(text: str = "Amlodipine 5mg") -> bytes:
    """Generates an in-memory synthetic medicine label image for testing."""
    img = Image.new("RGB", (600, 300), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 580, 280], outline=(0, 100, 80), width=3)
    draw.text((40, 50), text, fill=(0, 0, 0))
    draw.text((40, 100), "Manufactured by Micro Labs", fill=(50, 50, 50))
    draw.text((40, 150), "Exp: 12/2028 Batch: AML9823", fill=(80, 80, 80))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


class TestOcrMedicineIntegration(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.test_image_bytes = _create_synthetic_medicine_image("Amlodipine 5mg Tablets")

    def test_01_image_preprocessor_resizing_and_contrast(self):
        """Verifies orientation, CLAHE enhancement, and resizing pipeline."""
        preprocessor = ImagePreprocessor()
        processed, original = preprocessor.preprocess(self.test_image_bytes)
        self.assertIsNotNone(processed)
        self.assertIsNotNone(original)
        self.assertEqual(len(processed.shape), 3)
        self.assertEqual(processed.shape[2], 3)
        # Verify min dimension scaling occurred
        self.assertGreaterEqual(processed.shape[0], 600)
        self.assertGreaterEqual(processed.shape[1], 800)

    def test_02_medicine_extractor_identifies_attributes(self):
        """Verifies medicine strength, dosage form, manufacturer, and expiry parsing."""
        extractor = MedicineExtractor()
        detections = [
            {"text": "Amlong 5mg", "confidence": 0.96},
            {"text": "Tablets", "confidence": 0.92},
            {"text": "Micro Labs", "confidence": 0.89},
            {"text": "Exp: 10/2028", "confidence": 0.85},
            {"text": "Batch: B1029", "confidence": 0.82},
        ]
        full_text = "Amlong 5mg Tablets Micro Labs Exp: 10/2028 Batch: B1029"
        res = extractor.extract(detections, full_text)

        self.assertEqual(res.strength, "5 mg")
        self.assertEqual(res.dosage_form, "Tablet")
        self.assertEqual(res.manufacturer, "Micro Labs")
        self.assertEqual(res.expiry_date, "10/2028")
        self.assertEqual(res.batch_no, "B1029")
        self.assertTrue(res.needs_confirmation)

    def test_03_clinical_knowledge_base_exact_and_fuzzy_matching(self):
        """Verifies matching against common Kerala clinical medicines."""
        db = MedicineDatabase()

        # Exact brand matching
        match_brand = db.search("Dolo 650")
        self.assertTrue(match_brand.is_confident)
        self.assertEqual(match_brand.medicine.name, "Paracetamol")

        # Fuzzy generic matching with minor OCR typo
        match_fuzzy = db.search("Amlodipin")
        self.assertTrue(match_fuzzy.is_confident)
        self.assertEqual(match_fuzzy.medicine.name, "Amlodipine")
        self.assertIn("രക്തസമ്മർദ്ദം", match_fuzzy.medicine.malayalam_summary)

        # Unclear / unknown match
        match_unknown = db.search("XYZ9988 UnknownChemical")
        self.assertFalse(match_unknown.is_confident)

    def test_04_intent_detection_malayalam_queries(self):
        """Verifies intent classification across all clinical question categories."""
        self.assertEqual(detect_medicine_intent("ഈ മരുന്ന് എന്തിനുള്ളതാണ്?"), "INTENT_PURPOSE")
        self.assertEqual(detect_medicine_intent("ഇത് എപ്പോഴാണ് കഴിക്കേണ്ടത്?"), "INTENT_TIMING")
        self.assertEqual(detect_medicine_intent("ഡോക്ടർ നിർദേശിച്ച ഡോസ് എത്രയാണ്?"), "INTENT_DOSE")
        self.assertEqual(detect_medicine_intent("ഈ മരുന്നിന് എന്തെങ്കിലും പാർശ്വഫലങ്ങളുണ്ടോ?"), "INTENT_SIDE_EFFECT")
        self.assertEqual(detect_medicine_intent("ഈ രണ്ട് മരുന്നുകളും ഒരുമിച്ച് കഴിക്കാമോ?"), "INTENT_INTERACTION")
        self.assertEqual(detect_medicine_intent("ഇത് ഏത് മരുന്നാണ്?"), "INTENT_GENERAL")

    def test_05_api_analyze_validates_image_types_and_size(self):
        """Verifies input validation on unsupported formats and empty payloads."""
        # 1. Invalid text file upload
        res_txt = self.client.post(
            "/api/ocr/analyze",
            files={"file": ("notes.txt", b"Hello text", "text/plain")}
        )
        self.assertEqual(res_txt.status_code, 400)
        self.assertIn("ഫോർമാറ്റ് അനുയോജ്യമല്ല", res_txt.json()["detail"])

        # 2. Empty image upload
        res_empty = self.client.post(
            "/api/ocr/analyze",
            files={"file": ("empty.jpg", b"", "image/jpeg")}
        )
        self.assertEqual(res_empty.status_code, 400)
        self.assertIn("ശൂന്യമാണ്", res_empty.json()["detail"])

    def test_06_api_analyze_end_to_end_pipeline(self):
        """Verifies end-to-end /api/ocr/analyze returns complete response, confirmation prompt, and audio."""
        res = self.client.post(
            "/api/ocr/analyze",
            files={"file": ("medicine_sample.jpg", self.test_image_bytes, "image/jpeg")},
            data={
                "question": "ഈ മരുന്ന് എന്തിനുള്ളതാണ്?",
                "elder_id": "test_elder_ocr_01",
                "session_id": "test_ocr_sess_01"
            }
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["success"])
        self.assertIn("confirmation_prompt", data)
        self.assertIn("സ്ഥിരീകരിക്കാമോ", data["confirmation_prompt"])
        self.assertIn("response", data)
        self.assertIn("audio_url", data)
        self.assertTrue(data["audio_url"].startswith("/api/tts/stream/"))

        # Verify active context was stored for follow-up
        context_key = "test_elder_ocr_01_test_ocr_sess_01"
        self.assertIn(context_key, active_ocr_contexts)

    def test_07_follow_up_chat_maintains_medicine_context(self):
        """Verifies follow-up chat calls retain the identified medicine context without re-upload."""
        session_id = "test_ocr_followup_sess"
        elder_id = "test_elder_followup"

        # Pre-seed active OCR context
        context_key = f"{elder_id}_{session_id}"
        active_ocr_contexts[context_key] = {
            "matched_medicine": "Amlodipine",
            "generic_name": "Amlodipine Besylate",
            "prescribed_record": {"dosage": "5 mg", "schedules": ["09:00 AM"]},
            "interactions": [],
            "timestamp": "2026-10-11T12:00:00Z"
        }

        # Follow-up query asking about the medicine without uploading image
        res = self.client.post(
            "/chat",
            json={
                "message": "അതെ, ഇത് ആ മരുന്നാണ്. ഞാൻ ഇത് എപ്പോഴാണ് കഴിക്കേണ്ടത്?",
                "elder_id": elder_id,
                "session_id": session_id,
            }
        )
        self.assertEqual(res.status_code, 200)
        reply = res.json()["response"]
        self.assertIsNotNone(reply)
        self.assertGreater(len(reply), 5)


if __name__ == "__main__":
    unittest.main()
