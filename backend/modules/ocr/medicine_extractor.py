"""
Medicine Information Extractor Module.
Extracts active medicine name, brand, strength, unit, dosage form, manufacturer,
and batch/expiry from OCR text without hallucination.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("ocr.medicine_extractor")

DOSAGE_FORMS = (
    r'\btablets?\b', r'\btabs?\b', r'\bcapsules?\b', r'\bcaps?\b',
    r'\bsyrups?\b', r'\bsuspensions?\b', r'\bointments?\b', r'\bcreams?\b',
    r'\bgels?\b', r'\bdrops?\b', r'\binjections?\b', r'\binhalers?\b',
    r'\bsolution\b', r'\bemulsion\b', r'\blotions?\b', r'\bpowder\b',
    r'\bsachets?\b'
)

MANUFACTURERS = (
    'Micro Labs', 'Cipla', 'Sun Pharma', "Dr. Reddy's", 'GSK',
    'GlaxoSmithKline', 'Alkem', 'Glenmark', 'Mankind', 'Torrent Pharma',
    'Lupin', 'Abbott', 'Zydus', 'Cadila', 'Sanofi', 'Pfizer', 'Novartis',
    'USV', 'Aristo', 'Alembic', 'Troikaa', 'Intas', 'Apex', 'FDC', 'Hetero'
)

UNITS_REGEX = r'(?:mg|ml|mcg|µg|g|iu|%|w/v|w/w)'

STRENGTH_PATTERN = re.compile(
    r'\b(\d+(?:\.\d+)?)\s*((?:mg|ml|mcg|µg|g|iu|%|w/v|w/w)(?:\s*/\s*(?:\d+(?:\.\d+)?\s*)?(?:mg|ml|mcg|µg|g|iu|%|w/v|w/w))?)\b',
    re.IGNORECASE
)

PHARMACOPOEIA_PATTERN = re.compile(r'\b(?:I\.?P\.?|B\.?P\.?|U\.?S\.?P\.?)\b', re.IGNORECASE)

EXPIRY_PATTERN = re.compile(
    r'(?:exp(?:\.?|iry)?(?:\s*date)?[:\s]+)(\d{1,2}[/-]\d{2,4}|\w{3,9}\.?\s*\d{2,4})',
    re.IGNORECASE
)

BATCH_PATTERN = re.compile(
    r'(?:b(?:\.?\s*no|atch(?:\s*no)?)[:\s]+)([a-zA-Z0-9\-_]+)',
    re.IGNORECASE
)


@dataclass
class ExtractedMedicineInfo:
    medicine_name: Optional[str] = None
    brand_name: Optional[str] = None
    strength: Optional[str] = None
    unit: Optional[str] = None
    dosage_form: Optional[str] = None
    manufacturer: Optional[str] = None
    batch_no: Optional[str] = None
    expiry_date: Optional[str] = None
    other_details: List[str] = field(default_factory=list)
    confidence: str = "low"
    confidence_score: float = 0.0
    needs_confirmation: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "medicine_name": self.medicine_name,
            "brand_name": self.brand_name,
            "strength": self.strength,
            "unit": self.unit,
            "dosage_form": self.dosage_form,
            "manufacturer": self.manufacturer,
            "batch_no": self.batch_no,
            "expiry_date": self.expiry_date,
            "other_details": self.other_details,
            "confidence": self.confidence,
            "confidence_score": round(self.confidence_score, 2),
            "needs_confirmation": self.needs_confirmation,
        }


class MedicineExtractor:
    """Extracts structured medicine attributes from OCR detections."""

    def __init__(self):
        self._compiled_dosage = [re.compile(p, re.IGNORECASE) for p in DOSAGE_FORMS]

    def _clean_ocr_text(self, text: str) -> str:
        """Removes noise characters and normalizes whitespace."""
        cleaned = re.sub(r'[^\w\s\.\,\-\:\/\(\)\%]', ' ', text)
        return re.sub(r'\s+', ' ', cleaned).strip()

    def _identify_names(
        self,
        detections: List[Dict[str, Any]],
        clean_text: str
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Infers medicine name and brand from the highest confidence, prominent detections.
        Excludes generic words like 'TABLETS', 'EXPIRY', numbers, etc.
        """
        stopwords = frozenset({
            'tablet', 'tablets', 'tab', 'tabs', 'capsule', 'capsules', 'cap', 'caps',
            'syrup', 'suspension', 'injection', 'ointment', 'ip', 'bp', 'usp', 'rx',
            'exp', 'expiry', 'mfg', 'batch', 'date', 'mrp', 'rs', 'lic', 'no',
            'composition', 'contains', 'each', 'store', 'dry', 'cool', 'place',
            'protect', 'light', 'from', 'keep', 'out', 'of', 'reach', 'children',
            'for', 'use', 'only', 'warning', 'schedule', 'prescription', 'drug',
            'film', 'coated', 'all', 'taxes', 'incl', 'mg', 'ml', 'mcg', 'gm'
        })

        candidates: List[Tuple[str, float]] = []

        for d in detections:
            phrase = d.get('text', '').strip()
            conf = float(d.get('confidence', 0.0))
            if not phrase:
                continue

            words = phrase.split()
            filtered = [
                w for w in words
                if len(w) >= 3 and w.lower() not in stopwords and not re.match(r'^\d+$', w)
            ]
            if filtered:
                candidate_str = ' '.join(filtered)
                candidates.append((candidate_str, conf))

        if not candidates:
            return None, None

        # Sort candidate phrases by confidence score descending
        candidates.sort(key=lambda x: x[1], reverse=True)

        top_phrase = candidates[0][0]
        primary_name = top_phrase.capitalize()
        brand_name: Optional[str] = None

        if len(candidates) > 1:
            second_phrase = candidates[1][0]
            if second_phrase.lower() != top_phrase.lower():
                brand_name = second_phrase.title()

        return primary_name, brand_name

    def _evaluate_confidence(
        self,
        result: ExtractedMedicineInfo,
        detections: List[Dict[str, Any]]
    ) -> Tuple[float, str, bool]:
        """Calculates a reliable confidence metric."""
        if not detections:
            return 0.0, "low", True

        avg_ocr_conf = sum(float(d.get("confidence", 0.0)) for d in detections) / max(len(detections), 1)
        score = avg_ocr_conf * 0.5

        if result.medicine_name:
            score += 0.25
        if result.strength:
            score += 0.15
        if result.dosage_form:
            score += 0.1

        score = min(max(score, 0.0), 1.0)

        if score >= 0.75:
            level = "high"
        elif score >= 0.5:
            level = "medium"
        else:
            level = "low"

        # Safe clinical design: medicine photos should always prompt elderly user confirmation
        return score, level, True

    def extract(
        self,
        detections: List[Dict[str, Any]],
        full_text: str
    ) -> ExtractedMedicineInfo:
        """
        Parses OCR detections and returns ExtractedMedicineInfo.
        Does NOT hallucinate when OCR is unclear or no medicine is identified.
        """
        result = ExtractedMedicineInfo()
        clean_text = self._clean_ocr_text(full_text)

        # 1. Extract Strength and Unit
        strength_match = STRENGTH_PATTERN.search(clean_text)
        if strength_match:
            result.strength = f"{strength_match.group(1)} {strength_match.group(2)}".strip()
            result.unit = strength_match.group(2).lower()

        # 2. Extract Dosage Form
        for pattern in self._compiled_dosage:
            m = pattern.search(clean_text)
            if m:
                raw_form = m.group(0).capitalize()
                if raw_form.endswith('s') and len(raw_form) > 4:
                    raw_form = raw_form[:-1]
                result.dosage_form = raw_form
                break

        # 3. Extract Manufacturer
        for mfg in MANUFACTURERS:
            if re.search(r'\b' + re.escape(mfg) + r'\b', clean_text, re.IGNORECASE):
                result.manufacturer = mfg
                break

        # 4. Extract Expiry Date
        exp_match = EXPIRY_PATTERN.search(clean_text)
        if exp_match:
            result.expiry_date = exp_match.group(1).strip()

        # 5. Extract Batch Number
        batch_match = BATCH_PATTERN.search(clean_text)
        if batch_match:
            result.batch_no = batch_match.group(1).strip()

        # 6. Extract Medicine Name and Brand Name
        candidate_name, candidate_brand = self._identify_names(detections, clean_text)
        result.medicine_name = candidate_name
        result.brand_name = candidate_brand

        # 7. Check for Pharmacopoeia and Rx tags
        if PHARMACOPOEIA_PATTERN.search(clean_text):
            result.other_details.append("Pharmacopoeial Formulation")
        if re.search(r'\bRx\b', clean_text):
            result.other_details.append("Prescription Drug (Rx)")

        # 8. Evaluate confidence
        score, level, needs_confirm = self._evaluate_confidence(result, detections)
        result.confidence_score = score
        result.confidence = level
        result.needs_confirmation = needs_confirm

        return result


default_medicine_extractor = MedicineExtractor()
