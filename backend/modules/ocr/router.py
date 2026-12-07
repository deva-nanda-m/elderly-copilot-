"""
OCR Medicine Identification API Router.
Integrates PaddleOCR, Medicine Normalization, Elder Prescribed Records,
and Drug-Drug Interaction (DDI) Checks for the ElderCare chatbot.
"""

import hashlib
import io
import logging
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile, status
from pydantic import BaseModel

# Ensure root directory is accessible for ddi_checker and database
_root_dir = str(Path(__file__).resolve().parent.parent.parent)
if _root_dir not in sys.path:
    sys.path.insert(0, _root_dir)

from .image_preprocessor import ImagePreprocessor
from .medicine_db import MatchResult, default_medicine_db
from .medicine_extractor import ExtractedMedicineInfo, default_medicine_extractor
from .ocr_service import default_ocr_service

try:
    from modules.ddi_service import (
        DDIDatabaseError,
        check_interactions,
        evaluate_interaction_query,
        extract_medicine_from_interaction_query,
    )
except ImportError:
    from backend.modules.ddi_service import (
        DDIDatabaseError,
        check_interactions,
        evaluate_interaction_query,
        extract_medicine_from_interaction_query,
    )

try:
    from backend.database.mongodb import get_central_db
except ImportError:
    from backend.database.mongodb import get_central_db

logger = logging.getLogger("ocr.router")

router = APIRouter(prefix="/api/ocr", tags=["OCR Medicine Identification"])

# In-memory active OCR context store for follow-up conversational turns
# Key: f"{elder_id}_{session_id}" -> Context dict
active_ocr_contexts: Dict[str, Dict[str, Any]] = {}

ALLOWED_MIME_TYPES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/bmp",
    "application/octet-stream",
    "multipart/form-data",
}
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10 MB

# Bidirectional mapping between Malayalam clinical terminology/script and medicine records
MALAYALAM_MEDICINE_ALIASES: Dict[str, List[str]] = {
    "atorvastatin": [
        "അറ്റോർവാസ്റ്റാറ്റിൻ", "അറ്റോർവാസ്റ്റാറ്റിന്", "അറ്റോർവ", "കൊളസ്ട്രോൾ",
        "atorvastatin", "atorva", "lipitor", "storvas", "tonact"
    ],
    "paracetamol": [
        "പാരസെറ്റമോൾ", "പാരസെറ്റമോളിന്", "പാരസിറ്റമോൾ", "ഡോളോ", "കാൽപോൾ", "പനി", "വേദന",
        "paracetamol", "dolo", "calpol", "crocin", "pacimol"
    ],
    "metformin": [
        "മെറ്റ്ഫോർമിൻ", "മെറ്റ്ഫോർമിന്", "ഗ്ലൈക്കോമെറ്റ്", "ഷുഗർ", "പ്രമേഹം",
        "metformin", "glycomet", "glucophage", "obimet"
    ],
    "amlodipine": [
        "ആംലോഡിപൈൻ", "ആംലോഡിപൈന്", "ആംലോങ്", "പ്രഷർ", "ബിപി",
        "amlodipine", "amlong", "stamlo", "norvasc"
    ],
    "telmisartan": [
        "ടെൽമിസാർട്ടൻ", "ടെൽമിസാർട്ടന്", "ടെൽമ", "പ്രഷർ", "ബിപി",
        "telmisartan", "telma", "telmikind", "telvas"
    ],
    "cetirizine": [
        "സെറ്റിറിസിൻ", "സെറ്റിറിസിന്", "സെറ്റിറൈസിൻ", "സെറ്റ്സിൻ", "അലർജി", "തുമ്മൽ", "ജലദോഷം",
        "cetirizine", "cetzine", "zyrtec", "alerid", "okacet"
    ],
    "pantoprazole": [
        "പാൻ്റോപ്രസോൾ", "പാൻടോപ്രാസോൾ", "പാൻടോപ്രസോൾ", "പാൻ", "ഗ്യാസ്", "അസിഡിറ്റി",
        "pantoprazole", "pan", "pan-d", "pantocid"
    ],
    "aspirin": [
        "ആസ്പിരിൻ", "ആസ്പിരിന്", "എക്കോസ്പിരിൻ",
        "aspirin", "ecosprin", "disprin"
    ],
    "warfarin": [
        "വാർഫാരിൻ", "വാർഫാരിന്", "രക്തം കട്ടപിടിക്കാതിരിക്കാൻ",
        "warfarin", "coumadin"
    ],
    "ibuprofen": [
        "ഐബുപ്രോഫെൻ", "ഐബുപ്രോഫെന്", "ബ്രൂഫെൻ",
        "ibuprofen", "brufen", "advil", "combiflam"
    ],
    "simvastatin": [
        "സിംവാസ്റ്റാറ്റിൻ", "സിംവാസ്റ്റാറ്റിന്",
        "simvastatin", "zocor", "simvotin"
    ],
    "clarithromycin": [
        "ക്ലാരിത്രോമൈസിൻ", "ക്ലാരിത്രോമൈസിന്",
        "clarithromycin", "claribid", "biaxin"
    ],
    "cimetidine": [
        "സിമെറ്റിഡിൻ", "സിമെറ്റിഡിന്",
        "cimetidine", "tagamet"
    ],
}


def match_medicine_query(query_text: str, prescribed_med_name: str) -> bool:
    """Matches a query string in Malayalam or English to a prescribed medicine name."""
    if not query_text or not prescribed_med_name:
        return False
    q = query_text.lower().strip()
    p = prescribed_med_name.lower().strip()
    p_norm = normalize_med_token(p)
    q_norm = normalize_med_token(q)

    # 1. Direct or substring matching
    if p_norm and q_norm and (p_norm in q_norm or (len(q_norm) >= 4 and q_norm in p_norm)):
        return True
    if p_norm and q_norm and any(token in q_norm.split() for token in p_norm.split() if len(token) >= 4):
        return True

    # 2. Check Malayalam-English aliases
    for canonical, aliases in MALAYALAM_MEDICINE_ALIASES.items():
        if canonical in p_norm or p_norm in canonical:
            if any(alias in q for alias in aliases):
                return True

    return False


# =====================================================================
# MEDICINE NORMALIZATION & PRESCRIBED MATCHING ENGINE
# =====================================================================

def normalize_med_token(text: str) -> str:
    """Normalizes a medicine name string by stripping dosage forms, strengths, and pharmacopoeia marks."""
    if not text:
        return ""
    t = text.lower().strip()
    # Strip prefixes like "tab.", "cap.", "syr.", etc.
    t = re.sub(r'^(?:tab(?:\.|\s+)|tablet(?:\.|\s+)|cap(?:\.|\s+)|capsule(?:\.|\s+)|syr(?:\.|\s+)|syrup(?:\.|\s+)|inj(?:\.|\s+))', '', t)
    # Strip form words anywhere
    t = re.sub(r'\b(?:tablets?|tabs?|capsules?|caps?|syrups?|suspension|injections?|inj|drops?|cream|ointment|gel|solution)\b', ' ', t)
    # Strip pharmacopoeia standards
    t = re.sub(r'\b(?:ip|bp|usp)\b', ' ', t)
    # Strip strength patterns e.g. 500mg, 10 mg, 0.5mg
    t = re.sub(r'\b\d+(?:\.\d+)?\s*(?:mg|g|gm|mcg|ml|iu)\b', ' ', t)
    # Strip punctuation / non-word characters while preserving Malayalam and other Unicode alphabets
    t = re.sub(r'[^\w\s]', ' ', t)
    return re.sub(r'\s+', ' ', t).strip()


# Specific medicine drug/brand names (excludes bare symptoms/conditions so conversations like "എനിക്ക് പനിയുണ്ട്" aren't misidentified as medicines)
ACTUAL_MEDICINE_NAMES: Dict[str, List[str]] = {
    "atorvastatin": [
        "അറ്റോർവാസ്റ്റാറ്റിൻ", "അറ്റോർവാസ്റ്റാറ്റിന്", "അറ്റോർവ",
        "atorvastatin", "atorva", "lipitor", "storvas", "tonact"
    ],
    "paracetamol": [
        "പാരസെറ്റമോൾ", "പാരസെറ്റമോളിന്", "പാരസിറ്റമോൾ", "ഡോളോ", "കാൽപോൾ",
        "paracetamol", "dolo", "calpol", "crocin", "pacimol"
    ],
    "metformin": [
        "മെറ്റ്ഫോർമിൻ", "മെറ്റ്ഫോർമിന്", "ഗ്ലൈക്കോമെറ്റ്",
        "metformin", "glycomet", "glucophage", "obimet"
    ],
    "amlodipine": [
        "ആംലോഡിപൈൻ", "ആംലോഡിപൈന്", "ആംലോങ്",
        "amlodipine", "amlong", "stamlo", "norvasc"
    ],
    "telmisartan": [
        "ടെൽമിസാർട്ടൻ", "ടെൽമിസാർട്ടന്", "ടെൽമ",
        "telmisartan", "telma", "telmikind", "telvas"
    ],
    "cetirizine": [
        "സെറ്റിറിസിൻ", "സെറ്റിറിസിന്", "സെറ്റിറൈസിൻ", "സെറ്റ്സിൻ",
        "cetirizine", "cetzine", "zyrtec", "alerid", "okacet"
    ],
    "pantoprazole": [
        "പാൻ്റോപ്രസോൾ", "പാൻടോപ്രാസോൾ", "പാൻടോപ്രസോൾ",
        "pantoprazole", "pan-d", "pantocid"
    ],
    "aspirin": [
        "ആസ്പിരിൻ", "ആസ്പിരിന്", "എക്കോസ്പിരിൻ",
        "aspirin", "ecosprin", "disprin"
    ],
    "warfarin": [
        "വാർഫാരിൻ", "വാർഫാരിന്",
        "warfarin", "coumadin"
    ],
    "ibuprofen": [
        "ഐബുപ്രോഫെൻ", "ഐബുപ്രോഫെന്", "ബ്രൂഫെൻ",
        "ibuprofen", "brufen", "advil", "combiflam"
    ],
    "simvastatin": [
        "സിംവാസ്റ്റാറ്റിൻ", "സിംവാസ്റ്റാറ്റിന്",
        "simvastatin", "zocor", "simvotin"
    ],
    "clarithromycin": [
        "ക്ലാരിത്രോമൈസിൻ", "ക്ലാരിത്രോമൈസിന്",
        "clarithromycin", "claribid", "biaxin"
    ],
    "cimetidine": [
        "സിമെറ്റിഡിൻ", "സിമെറ്റിഡിന്",
        "cimetidine", "tagamet"
    ],
}


def detect_unprescribed_medicine_in_query(
    query_text: str,
    prescribed_records: List[Dict[str, Any]],
    active_ocr: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """
    Detects if the user is asking about a specific medicine that is NOT
    present in their prescribed caregiver dashboard records.
    Returns the detected medicine name or label if unprescribed, otherwise None.
    NEVER classifies general conversational words as medicines.
    """
    if not query_text or not query_text.strip():
        return None
    q = query_text.strip()
    ql = q.lower()

    # Explicit medication keywords indicating a medicine-related inquiry
    has_med_keywords = any(kw in ql for kw in [
        "മരുന്ന്", "മരുന്ന", "മരുന്നുകൾ", "ഗുളിക", "ഗുളികകൾ", "medicine", "medicines",
        "tablet", "tablets", "capsule", "syrup", "കുറിപ്പടി", "prescription",
        "ഡോസ് എത്ര", "എത്ര ഡോസ്", "prescribed dose", "dosage"
    ])

    # 1. Check if active OCR identified a medicine not in prescribed records
    if active_ocr and active_ocr.get("matched_medicine"):
        ocr_med = active_ocr["matched_medicine"]
        ocr_norm = normalize_med_token(ocr_med)
        matched = False
        for p in prescribed_records:
            p_name = p.get("name", "")
            if normalize_med_token(p_name) == ocr_norm or match_medicine_query(ocr_med, p_name):
                matched = True
                break
        if not matched:
            return ocr_med

    # 2. Check known specific medicine drug and brand names
    for canonical, aliases in ACTUAL_MEDICINE_NAMES.items():
        found_alias = None
        for a in aliases:
            # For English aliases, require word boundary matching to avoid false substrings
            if a.isascii():
                if re.search(r'\b' + re.escape(a) + r'\b', ql):
                    found_alias = a
                    break
            else:
                if a in ql:
                    found_alias = a
                    break
        if found_alias:
            # Check if this canonical/alias matches ANY prescribed medicine
            is_prescribed = False
            for p in prescribed_records:
                p_name = p.get("name", "")
                if match_medicine_query(found_alias, p_name) or canonical in normalize_med_token(p_name):
                    is_prescribed = True
                    break
            if not is_prescribed:
                return found_alias

    # 3. Check medicine database for confident matches
    try:
        from modules.ocr.medicine_db import default_medicine_db
        res = default_medicine_db.search(q)
        if res and res.is_confident and res.medicine:
            db_med_name = res.medicine.name
            is_prescribed = False
            for p in prescribed_records:
                if match_medicine_query(db_med_name, p.get("name", "")):
                    is_prescribed = True
                    break
            if not is_prescribed:
                return db_med_name
    except Exception:
        pass

    # 4. Pattern extraction ONLY when explicit medication keywords are present
    if has_med_keywords:
        # Match patterns like: "<name> എന്ന മരുന്ന്", "<name> മരുന്ന്", "<name> ഗുളിക", "<name> tablet"
        pattern_matches = re.findall(
            r'([a-zA-Z\u0d00-\u0d7f]{3,})\s+(?:എന്ന\s+)?(?:മരുന്ന്|ഗുളിക|tablet|medicine)',
            ql
        )
        for cand in pattern_matches:
            cand = cand.strip()
            # Ignore demonstratives, pronouns, or generic qualifiers
            if cand in [
                "ഈ", "ഈ മരുന്ന്", "ഒരു", "മറ്റൊരു", "എന്റെ", "നിങ്ങളുടെ", "നല്ല", "ഏത്",
                "എന്തൊക്കെ", "ഏതൊക്കെ", "ഏതെല്ലാം", "കഴിക്കുന്ന", "കഴിക്കേണ്ട", "കഴിക്കാനുള്ള",
                "this", "that", "which", "what",
            ]:
                continue
            if not any(match_medicine_query(cand, p.get("name", "")) for p in prescribed_records):
                return cand

    return None


def build_unprescribed_precautionary_statement(
    med_name: Optional[str] = None,
    salutation: str = "പ്രിയപ്പെട്ടവരേ",
    is_english: bool = False,
) -> str:
    """
    Returns a clear, protective precautionary statement when a queried medicine
    is not prescribed in the elder's caregiver dashboard.
    """
    if is_english:
        label = f"'{med_name}'" if med_name else "This medicine"
        return (
            f"{label} is not prescribed in your caregiver dashboard. "
            "If your doctor recently prescribed a new medicine or adjusted your dosage, "
            "please consult your caregiver so they can verify and update it in your dashboard before taking it. "
            "Please never take unprescribed medicines on your own!"
        )

    if med_name and med_name not in ["മരുന്ന്", "ഗുളിക", "ഈ മരുന്ന്"]:
        return (
            f"{salutation}, '{med_name}' എന്ന മരുന്ന് കെയർഗിവർ നൽകിയ കുറിപ്പടിയിലോ ഡാഷ്‌ബോർഡിലോ ഉൾപ്പെടുത്തിയിട്ടില്ല. "
            "ഡോക്ടർ പുതിയ മരുന്നോ പുതിയ അളവോ നിർദേശിച്ചിട്ടുണ്ടെങ്കിൽ, അത് സ്വന്തമായി കഴിക്കാതെ ദയവായി കെയർഗിവറോട് ചോദിച്ച് ഡാഷ്‌ബോർഡിൽ ചേർക്കാൻ പറയുക കേട്ടോ. "
            "ഡോക്ടറും കെയർഗിവറും നിർദേശിക്കാത്ത മരുന്നുകൾ ഒരിക്കലും കഴിക്കരുത്!"
        )
    else:
        return (
            f"{salutation}, നിങ്ങൾ ചോദിച്ച ഈ മരുന്ന് കെയർഗിവർ നൽകിയ കുറിപ്പടിയിലോ ഡാഷ്‌ബോർഡിലോ ഉൾപ്പെടുത്തിയിട്ടില്ല. "
            "ഡോക്ടർ പുതിയ മരുന്നോ പുതിയ അളവോ നിർദേശിച്ചിട്ടുണ്ടെങ്കിൽ, അത് സ്വന്തമായി കഴിക്കാതെ ദയവായി കെയർഗിവറോട് ചോദിച്ച് ഡാഷ്‌ബോർഡിൽ ചേർക്കാൻ പറയുക കേട്ടോ. "
            "ഡോക്ടറും കെയർഗിവറും നിർദേശിക്കാത്ത മരുന്നുകൾ ഒരിക്കലും കഴിക്കരുത്!"
        )


def translate_meal_relation_to_malayalam(text: Optional[str]) -> str:
    """Translates meal relation or diet instructions completely to Malayalam."""
    if not text:
        return ""
    t = str(text).strip()
    tl = t.lower()

    # Exact or common phrases
    mapping = {
        "after food": "ഭക്ഷണത്തിന് ശേഷം",
        "after_food": "ഭക്ഷണത്തിന് ശേഷം",
        "after meals": "ഭക്ഷണത്തിന് ശേഷം",
        "after meal": "ഭക്ഷണത്തിന് ശേഷം",
        "after eating": "ഭക്ഷണത്തിന് ശേഷം",
        "take after food": "ഭക്ഷണത്തിന് ശേഷം",
        "before food": "ഭക്ഷണത്തിന് മുൻപ്",
        "before_food": "ഭക്ഷണത്തിന് മുൻപ്",
        "before meals": "ഭക്ഷണത്തിന് മുൻപ്",
        "before meal": "ഭക്ഷണത്തിന് മുൻപ്",
        "take before food": "ഭക്ഷണത്തിന് മുൻപ്",
        "empty stomach": "വെറുംവയറ്റിൽ",
        "empty_stomach": "വെറുംവയറ്റിൽ",
        "on empty stomach": "വെറുംവയറ്റിൽ",
        "with food": "ഭക്ഷണത്തോടൊപ്പം",
        "with_food": "ഭക്ഷണത്തോടൊപ്പം",
        "with meals": "ഭക്ഷണത്തോടൊപ്പം",
        "along with food": "ഭക്ഷണത്തോടൊപ്പം",
        "bedtime": "രാത്രി ഉറങ്ങുന്നതിന് മുൻപ്",
        "at bedtime": "രാത്രി ഉറങ്ങുന്നതിന് മുൻപ്",
        "before bed": "രാത്രി ഉറങ്ങുന്നതിന് മുൻപ്",
        "before sleep": "രാത്രി ഉറങ്ങുന്നതിന് മുൻപ്",
        "after breakfast": "പ്രഭാതഭക്ഷണത്തിന് ശേഷം",
        "before breakfast": "പ്രഭാതഭക്ഷണത്തിന് മുൻപ്",
        "after lunch": "ഉച്ചഭക്ഷണത്തിന് ശേഷം",
        "before lunch": "ഉച്ചഭക്ഷണത്തിന് മുൻപ്",
        "after dinner": "അത്താഴത്തിന് ശേഷം",
        "before dinner": "അത്താഴത്തിന് മുൻപ്",
        "take as directed": "ഡോക്ടർ നിർദേശിച്ചതുപോലെ",
        "as directed": "ഡോക്ടർ നിർദേശിച്ചതുപോലെ",
        "with water": "വെള്ളത്തോടൊപ്പം",
        "with warm water": "ചെറുചൂടുവെള്ളത്തോടൊപ്പം",
        "take with water after food": "ഭക്ഷണത്തിന് ശേഷം വെള്ളത്തോടൊപ്പം",
        "take after food with water": "ഭക്ഷണത്തിന് ശേഷം വെള്ളത്തോടൊപ്പം",
        "take with water before food": "ഭക്ഷണത്തിന് മുൻപ് വെള്ളത്തോടൊപ്പം",
        "take before food with water": "ഭക്ഷണത്തിന് മുൻപ് വെള്ളത്തോടൊപ്പം",
    }

    if tl in mapping:
        return mapping[tl]

    # Substring matching for English patterns
    if "take with water after food" in tl or "take after food with water" in tl:
        return "ഭക്ഷണത്തിന് ശേഷം വെള്ളത്തോടൊപ്പം"
    if "take with water before food" in tl or "take before food with water" in tl:
        return "ഭക്ഷണത്തിന് മുൻപ് വെള്ളത്തോടൊപ്പം"
    if "after food" in tl or "after meal" in tl or "after meals" in tl:
        res = "ഭക്ഷണത്തിന് ശേഷം"
        if "water" in tl:
            res += " വെള്ളത്തോടൊപ്പം"
        return res
    if "before food" in tl or "before meal" in tl or "before meals" in tl:
        res = "ഭക്ഷണത്തിന് മുൻപ്"
        if "water" in tl:
            res += " വെള്ളത്തോടൊപ്പം"
        return res
    if "empty stomach" in tl:
        return "വെറുംവയറ്റിൽ"
    if "with food" in tl or "with meal" in tl:
        return "ഭക്ഷണത്തോടൊപ്പം"
    if "bedtime" in tl or "before sleep" in tl:
        return "രാത്രി ഉറങ്ങുന്നതിന് മുൻപ്"

    # If already in Malayalam or partially in Malayalam, clean out English wrappers
    cleaned = re.sub(r'(?i)\b(take\s+)?(after\s*food|before\s*food|with\s*food|empty\s*stomach)\b', '', t).strip()
    cleaned = re.sub(r'^[,\s\(\)\[\]\-]+|[,\s\(\)\[\]\-]+$', '', cleaned)
    return cleaned or t


def format_time_label_malayalam(time_str: str) -> str:
    """Formats time with Malayalam period label while preserving clock time."""
    s = str(time_str).strip()
    if not s:
        return ""
    m = re.match(r"^(\d{1,2}):(\d{2})\s*(AM|PM)?$", s, re.IGNORECASE)
    if m:
        hr = int(m.group(1))
        mn = m.group(2)
        ampm = (m.group(3) or "").upper()
        if not ampm:
            if hr >= 12:
                ampm = "PM"
                if hr > 12:
                    hr -= 12
            else:
                ampm = "AM"
                if hr == 0:
                    hr = 12

        if ampm == "AM":
            period = "രാവിലെ"
        else:
            if hr == 12 or hr <= 3:
                period = "ഉച്ചയ്ക്ക്"
            elif hr <= 6:
                period = "വൈകുന്നേരം"
            else:
                period = "രാത്രി"
        return f"{period} {s}"
    return s


def format_schedule_timing_malayalam(prescribed_record: Dict[str, Any], display_name: str) -> str:
    """
    Constructs a fluent, deduplicated, completely translated Malayalam timing response.
    Never repeats 'after food' / 'ഭക്ഷണത്തിന് ശേഷം'.
    """
    if not prescribed_record:
        return (
            f"ഈ മരുന്ന് എപ്പോഴാണ് കഴിക്കേണ്ടതെന്ന സമയം കെയർഗിവർ നൽകിയ വിവരങ്ങളിൽ ലഭ്യമല്ല. "
            "ദയവായി കെയർഗിവറോടോ ഡോക്ടറോടോ ചോദിച്ച് സമയം മനസ്സിലാക്കുമല്ലോ."
        )

    # 1. Collect and deduplicate times
    times_list = list(prescribed_record.get("times") or [])
    if not times_list and prescribed_record.get("schedules"):
        for sc in prescribed_record["schedules"]:
            m = re.search(r'\b\d{1,2}:\d{2}\s*(?:AM|PM)?\b', str(sc), re.IGNORECASE)
            if m:
                t_val = m.group(0).strip()
                if t_val not in times_list:
                    times_list.append(t_val)

    # 2. Collect and deduplicate instruction / diet
    raw_instructions = []
    if prescribed_record.get("instructions"):
        raw_instructions.append(str(prescribed_record["instructions"]))
    if prescribed_record.get("diet"):
        raw_instructions.append(str(prescribed_record["diet"]))
    if prescribed_record.get("meal_relation"):
        raw_instructions.append(str(prescribed_record["meal_relation"]))

    # Also inspect schedules for meal relations
    raw_scheds = prescribed_record.get("schedules") or []
    for sc in raw_scheds:
        m_paren = re.search(r'\(([^)]+)\)', str(sc))
        if m_paren:
            raw_instructions.append(m_paren.group(1).strip())

    translated_instrs = []
    for raw in raw_instructions:
        tr = translate_meal_relation_to_malayalam(raw).strip()
        if tr and tr not in translated_instrs:
            translated_instrs.append(tr)

    # Deduplicate: if shorter phrase is contained in longer phrase, drop shorter
    chosen_instr = ""
    if translated_instrs:
        translated_instrs.sort(key=len, reverse=True)
        # Keep longest descriptive instruction
        chosen_instr = translated_instrs[0]

    # Format times with Malayalam
    if times_list:
        formatted_times = [format_time_label_malayalam(t) for t in times_list]
        if len(formatted_times) == 1:
            times_phrase = f"{formatted_times[0]} മണിക്ക്"
        else:
            times_phrase = f"{', '.join(formatted_times)} എന്നീ സമയങ്ങളിൽ"

        if chosen_instr:
            return (
                f"കുറിപ്പടി പ്രകാരം {display_name} കഴിക്കേണ്ട സമയം: {times_phrase}, {chosen_instr} ആണ്. "
                "സമയത്ത് തന്നെ മരുന്ന് കഴിക്കാൻ മറക്കരുതേ!"
            )
        else:
            return (
                f"കുറിപ്പടി പ്രകാരം {display_name} കഴിക്കേണ്ട സമയം: {times_phrase} ആണ്. "
                "സമയത്ത് തന്നെ മരുന്ന് കഴിക്കാൻ മറക്കരുതേ!"
            )
    elif chosen_instr:
        return (
            f"കുറിപ്പടി പ്രകാരം {display_name} കഴിക്കേണ്ടത് {chosen_instr} ആണ്. "
            "സമയത്ത് തന്നെ മരുന്ന് കഴിക്കാൻ മറക്കരുതേ!"
        )
    else:
        return (
            f"ഈ മരുന്ന് എപ്പോഴാണ് കഴിക്കേണ്ടതെന്ന സമയം കെയർഗിവർ നൽകിയ വിവരങ്ങളിൽ ലഭ്യമല്ല. "
            "ദയവായി കെയർഗിവറോടോ ഡോക്ടറോടോ ചോദിച്ച് സമയം മനസ്സിലാക്കുമല്ലോ."
        )


def serialize_prescribed_record(m: Any) -> Dict[str, Any]:
    """Safely serializes a Medicine record into a dictionary with string schedule representations."""
    if isinstance(m, dict):
        med_id = m.get("id", "")
        name = m.get("name", "")
        dosage = m.get("dosage", "")
        instructions = m.get("instructions")
        raw_scheds = m.get("schedules", []) or []
        prescribed_by = m.get("prescribed_by")
        is_active = m.get("is_active", True)
    else:
        med_id = getattr(m, "id", "")
        name = getattr(m, "name", "")
        dosage = getattr(m, "dosage", "")
        instructions = getattr(m, "instructions", None)
        raw_scheds = getattr(m, "schedules", []) or []
        prescribed_by = getattr(m, "prescribed_by", None)
        is_active = getattr(m, "is_active", True)

    formatted_schedules = []
    times_list = []
    for s in raw_scheds:
        if isinstance(s, dict):
            t = s.get("time") or s.get("time_of_day") or ""
            dose = s.get("dose") or dosage or ""
            meal = s.get("meal_relation") or ""
            sp_instr = s.get("special_instructions") or ""
        else:
            t = getattr(s, "time", None) or getattr(s, "time_of_day", None) or ""
            dose = getattr(s, "dose", None) or dosage or ""
            meal = getattr(s, "meal_relation", None) or ""
            sp_instr = getattr(s, "special_instructions", None) or ""

        meal_tr = translate_meal_relation_to_malayalam(meal)
        sp_instr_tr = translate_meal_relation_to_malayalam(sp_instr)

        parts = []
        if t:
            parts.append(t)
            times_list.append(t)

        # Deduplicate meal and special instructions cleanly
        chosen_s_instr = ""
        if sp_instr_tr and meal_tr:
            if meal_tr.lower() in sp_instr_tr.lower():
                chosen_s_instr = sp_instr_tr
            elif sp_instr_tr.lower() in meal_tr.lower():
                chosen_s_instr = meal_tr
            elif sp_instr_tr.lower() == meal_tr.lower():
                chosen_s_instr = meal_tr
            else:
                chosen_s_instr = f"{meal_tr}, {sp_instr_tr}"
        elif meal_tr:
            chosen_s_instr = meal_tr
        elif sp_instr_tr:
            chosen_s_instr = sp_instr_tr

        if chosen_s_instr:
            parts.append(f"({chosen_s_instr})")

        formatted = " ".join(parts).strip()
        if formatted:
            formatted_schedules.append(formatted)

    return {
        "id": med_id,
        "name": name,
        "dosage": dosage,
        "instructions": instructions,
        "schedules": formatted_schedules,
        "times": times_list,
        "prescribed_by": prescribed_by,
        "is_active": is_active,
    }


def match_prescribed_medicines(
    extracted_name: Optional[str],
    clinical_med: Optional[Any],
    prescribed_meds: List[Any],
    extracted_strength: Optional[str] = None,
    extracted_form: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], bool, List[Dict[str, Any]]]:
    """
    Matches OCR identified medicine against the elder's prescribed medicines.
    Returns: (best_match_dict, is_ambiguous, candidate_list)
    """
    if not prescribed_meds:
        return None, False, []

    candidates = []

    # Normalized tokens from OCR and clinical database
    ocr_norm = normalize_med_token(extracted_name or "")
    clinical_norm = normalize_med_token(clinical_med.name) if (clinical_med and hasattr(clinical_med, "name")) else ""
    generic_norm = normalize_med_token(clinical_med.generic_name) if (clinical_med and hasattr(clinical_med, "generic_name")) else ""
    brand_norms = [normalize_med_token(b) for b in getattr(clinical_med, "brand_names", []) or []]

    for p in prescribed_meds:
        p_dict = serialize_prescribed_record(p)
        p_name = p_dict["name"]
        p_norm = normalize_med_token(p_name)
        if not p_norm:
            continue

        score = 0.0

        # 1. Exact normalized name match
        if (ocr_norm and p_norm == ocr_norm) or (clinical_norm and p_norm == clinical_norm):
            score = 1.0
        elif generic_norm and p_norm == generic_norm:
            score = 0.95
        elif p_norm in brand_norms:
            score = 0.95
        # 2. Substring matching
        elif (ocr_norm and (p_norm in ocr_norm or ocr_norm in p_norm)) or \
             (clinical_norm and (p_norm in clinical_norm or clinical_norm in p_norm)) or \
             (generic_norm and (p_norm in generic_norm or generic_norm in p_norm)):
            score = 0.85
        # 2b. Malayalam and clinical alias matching
        elif match_medicine_query(extracted_name or clinical_norm or generic_norm or "", p_name):
            score = 0.88
        else:
            # 3. Word token set overlap
            p_words = set(p_norm.split())
            query_words = set((ocr_norm + " " + clinical_norm + " " + generic_norm).split())
            common = {w for w in (p_words & query_words) if len(w) >= 4}
            if common:
                score = 0.70

        if score >= 0.70:
            # Strength bonus
            if extracted_strength:
                norm_str = re.sub(r'\s+', '', extracted_strength.lower())
                p_str = re.sub(r'\s+', '', (p_dict["dosage"] or "").lower())
                if norm_str in p_str or p_str in norm_str:
                    score += 0.20
            candidates.append((score, p_dict))

    if not candidates:
        return None, False, []

    candidates.sort(key=lambda x: x[0], reverse=True)

    # Check for ambiguity: multiple candidates with equal top scores having different names or dosages
    top_score = candidates[0][0]
    top_matches = [c[1] for c in candidates if c[0] >= top_score - 0.05]

    if len(top_matches) > 1:
        distinct_keys = {f"{m['name']}_{m['dosage']}".lower() for m in top_matches}
        if len(distinct_keys) > 1:
            return None, True, top_matches

    return candidates[0][1], False, [candidates[0][1]]


# =====================================================================
# INTENT DETECTION ENGINE FOR MEDICINE QUERIES
# =====================================================================

def detect_medicine_intent(question: Optional[str]) -> str:
    """
    Classifies the user's question regarding an identified medicine
    into standardized intent categories (Malayalam and English).
    Returns INTENT_GENERAL for general non-medication conversation.
    """
    if not question or not question.strip():
        return "INTENT_GENERAL"

    q_lower = question.lower().strip()

    # 1. Drug-Drug Interaction
    if any(k in q_lower for k in [
        "ഒരുമിച്ച് കഴിക്കാമോ", "ഒരുമിച്ച് കഴിച്ചാൽ", "കൂടെ കഴിക്കാമോ", "കൂടെ കഴിച്ചാൽ",
        "ഒപ്പം കഴിക്കാമോ", "ഒപ്പം കഴിച്ചാൽ", "ചേർത്ത് കഴിക്കാമോ", "ചേർത്ത് കഴിച്ചാൽ",
        "കൂടി കഴിക്കാമോ", "കൂടി കഴിച്ചാൽ",
        "മറ്റൊരു മരുന്ന്", "രണ്ട് മരുന്ന്", "രണ്ടും കൂടി കഴിക്കാമോ", "ഇടകലർത്തി", "ഇടപെടൽ",
        "മരുന്നുകൾ തമ്മിൽ", "മരുന്നുകളും തമ്മിൽ", "ഗുളികകൾ തമ്മിൽ",
        "കോൺഫ്ലക്റ്റ്", "കോൺഫ്ലിക്റ്റ്", "ഇന്ററാക്ഷൻ",
        "പുതിയ മരുന്ന് കഴിക്കാമോ", "പുതിയ ഗുളിക കഴിക്കാമോ",
        "drug interaction", "drug conflict", "conflict between", "combine with other",
        "take together with other", "interactions between", "interact with each other",
        "together with my other", "interact with", "interaction with", "interactions with",
        "combine with my", "take with my medicine", "take with my medicines",
        "take with my medication", "take with my medications",
        "take with my tablet", "take with my tablets",
        "along with my medicine", "along with my medicines",
        "along with my medications", "along with my tablets",
        "safe with my medicine", "safe with my medicines",
        "safe to take with",
    ]):
        return "INTENT_INTERACTION"

    # Pattern-based interaction checks for "Can I take X with Y?" / "Is X safe with Y?" / "X കൂടെ Y കഴിക്കാമോ?"
    has_mal_intake_q = any(
        w in q_lower
        for w in ["കഴിക്കാമോ", "കഴിച്ചാൽ", "കുഴപ്പമുണ്ടോ", "പ്രശ്നമുണ്ടോ", "സുരക്ഷിതമാണോ", "ഉപയോഗിക്കാമോ", "എടുക്കാമോ"]
    )
    has_mal_co_admin = any(
        w in q_lower
        for w in [
            "ഒരുമിച്ച്", "ഇടകലർത്തി", "ഇടപെടൽ", "ചേർത്ത്",
            "മരുന്നുകളുടെ കൂടെ", "മരുന്നിന്റെ കൂടെ", "മരുന്നിനൊപ്പം", "മരുന്നുമായി",
            "ഗുളികയുടെ കൂടെ", "ഗുളികയോടൊപ്പം",
        ]
    ) or (
        any(w in q_lower for w in ["കൂടെ", "ഒപ്പം", "കൂടി"])
        and not any(f in q_lower for f in ["ഭക്ഷണത്തോടൊപ്പം", "ഭക്ഷണത്തിന്റെ കൂടെ", "വെള്ളത്തോടൊപ്പം", "വെള്ളത്തിന്റെ കൂടെ"])
        and (
            any(w in q_lower for w in ["മരുന്ന", "ഗുളിക"])
            or any(alias in q_lower for aliases in ACTUAL_MEDICINE_NAMES.values() for alias in aliases)
        )
    )
    has_pair_conflict_q = (
        any(w in q_lower for w in ["തമ്മിൽ", "കോൺഫ്ലക്റ്റ്", "കോൺഫ്ലിക്റ്റ്", "conflict", "ഇന്ററാക്ഷൻ", "interaction", "clash"])
        and any(w in q_lower for w in ["മരുന്ന", "ഗുളിക", "medicine", "medicines", "medication", "medications", "tablet", "tablets", "drug", "pill"])
    )
    if (
        re.search(r"\b(?:can|could|may|should)\s+i\s+(?:take|start|use|add|combine)\b.*\b(?:with|along with|together)\b", q_lower)
        or re.search(r"\b(?:is|are)\s+.+\s+safe\s+(?:with|to\s+take\s+with|along\s+with)\b", q_lower)
        or re.search(r"\b(?:does|will|would|could|can)\s+.+\s+(?:interact|clash)\b", q_lower)
        or re.search(r"\b(?:safe\s+to\s+take|take\s+(?:this|a)\s+new\s+(?:medicine|tablet|drug|pill))\b", q_lower)
        or has_pair_conflict_q
        or (has_mal_intake_q and has_mal_co_admin)
        or (
            any(w in q_lower for w in ["കുഴപ്പമുണ്ടോ", "പ്രശ്നമുണ്ടോ", "സുരക്ഷിതമാണോ"])
            and (
                any(w in q_lower for w in ["കൂടെ", "ഒപ്പം", "ഒരുമിച്ച്", "ചേർത്ത്", "കൂടി", "തമ്മിൽ", "മരുന്ന", "ഗുളിക"])
                or any(alias in q_lower for aliases in ACTUAL_MEDICINE_NAMES.values() for alias in aliases)
            )
        )
    ):
        return "INTENT_INTERACTION"

    # 2. Timing / Schedule
    if any(k in q_lower for k in [
        "ഈ മരുന്ന് എപ്പോഴാണ് കഴിക്കേണ്ടത്", "എപ്പോഴാണ് കഴിക്കേണ്ടത്", "എപ്പോഴാ കഴിക്കേണ്ടത്",
        "മരുന്ന് എപ്പോൾ കഴിക്കണം", "ഗുളിക എപ്പോഴാ", "മരുന്നിന്റെ സമയം", "ഗുളിക കഴിക്കുന്ന സമയം",
        "ഭക്ഷണത്തിന് ശേഷമാണോ", "ഭക്ഷണത്തിന് മുൻപാണോ", "വെറും വയറ്റിലാണോ",
        "when should i take", "when to take", "take before food", "take after food",
        "empty stomach", "medicine schedule", "medication timing"
    ]):
        return "INTENT_TIMING"

    # 3. Prescribed Dose
    if any(k in q_lower for k in [
        "ഈ മരുന്ന് എത്ര അളവിൽ കഴിക്കണം", "എത്ര അളവിൽ കഴിക്കണം", "എത്ര ഗുളിക കഴിക്കണം",
        "എത്ര ഗുളികയാണ് കഴിക്കേണ്ടത്", "എത്ര ഗുളിക", "ഡോക്ടർ നിർദേശിച്ച ഡോസ്",
        "നിർദേശിച്ച ഡോസ്", "ഡോസ് എത്ര", "ഡോസ് എത്രയാണ്",
        "prescribed dose", "prescribed amount", "how many tablets",
        "what dosage", "medicine dose", "dosage for"
    ]):
        return "INTENT_DOSE"

    # 4. Side Effects & Precautions
    if any(k in q_lower for k in [
        "പാർശ്വഫല", "പാർശ്വ", "മരുന്നിന്റെ ദോഷം", "ഗുളികയുടെ ദോഷം",
        "side effect", "side effects", "adverse effect", "adverse reaction"
    ]):
        return "INTENT_SIDE_EFFECT"

    # 5. Purpose / Indication
    if any(k in q_lower for k in [
        "ഈ മരുന്ന് എന്തിനുള്ളതാണ്", "ഈ മരുന്ന് എന്തിനാണ്", "മരുന്ന് എന്തിനാണ്",
        "ഗുളിക എന്തിനാണ്", "എന്തിനുള്ള മരുന്ന്", "എന്തിനുള്ള ഗുളിക",
        "മരുന്നിന്റെ ഉപയോഗം", "ഗുളികയുടെ ഉപയോഗം",
        "what is this medicine for", "purpose of this medicine",
        "what is this tablet for", "why is this medicine"
    ]):
        return "INTENT_PURPOSE"

    # 6. List of medicines / Schedules
    if any(k in q_lower for k in [
        "എന്തൊക്കെ മരുന്ന്", "എന്തൊക്കെ മരുന്നുകൾ", "എന്തൊക്കെ മരുന്നാണ്", "എന്തൊക്കെ മരുന്നുകളാണ്",
        "ഏതൊക്കെ മരുന്ന്", "ഏതൊക്കെ മരുന്നാണ്", "ഏതൊക്കെ മരുന്നുകൾ", "ഏതൊക്കെ മരുന്നുകളാണ്",
        "എന്തൊക്കെ ഗുളിക", "എന്തൊക്കെ ഗുളികയാണ്", "ഏതൊക്കെ ഗുളിക", "ഏതൊക്കെ ഗുളികയാണ്",
        "മരുന്നുകൾ ഏതെല്ലാം", "മരുന്നുകൾ ഏതൊക്കെയാണ്", "ഗുളികകൾ ഏതൊക്കെയാണ്",
        "എന്റെ മരുന്നുകൾ", "എന്റെ മരുന്ന", "എനിക്ക് എന്തൊക്കെ മരുന്ന", "കുറിപ്പടിയിലെ മരുന്ന",
        "കഴിക്കേണ്ട മരുന്ന", "കഴിക്കാനുള്ള മരുന്ന", "കഴിക്കുന്ന മരുന്ന",
        "what medicines", "what medications", "my medicines", "my medications",
        "which medicines", "list of medicines", "list of my medicines",
    ]):
        return "INTENT_LIST"

    # 7. Medication Reminder Acknowledgement: Not Taken (checked BEFORE Taken to avoid negative substring collisions)
    if any(k in q_lower for k in [
        "ഇതുവരെ കഴിച്ചിട്ടില്ല", "ഇതുവരെ കഴിച്ചില്ല", "ഇല്ല, കഴിച്ചിട്ടില്ല", "ഇല്ല കഴിച്ചിട്ടില്ല",
        "ഇല്ല, കഴിച്ചില്ല", "ഇല്ല കഴിച്ചില്ല", "മരുന്ന് കഴിച്ചിട്ടില്ല", "മരുന്ന് കഴിച്ചില്ല",
        "ഗുളിക കഴിച്ചിട്ടില്ല", "ഗുളിക കഴിച്ചില്ല", "കഴിച്ചിട്ടില്ല", "കഴിച്ചില്ല",
        "കഴിക്കാൻ പറ്റിയില്ല", "കഴിക്കാൻ കഴിഞ്ഞില്ല", "കഴിക്കാൻ സാധിച്ചില്ല",
        "എടുത്തിട്ടില്ല", "എടുത്തില്ല", "മറന്നുപോയി", "മറന്നു", "കഴിക്കില്ല",
        "did not take", "didn't take", "not taken", "haven't taken", "have not taken", "not yet"
    ]) or re.fullmatch(r"\s*(?:ഇല്ല|വേണ്ട|പറ്റിയില്ല|no|nope)\s*[.!]?\s*", q_lower):
        return "INTENT_ACKNOWLEDGE_NOT_TAKEN"

    # 8. Medication Reminder Acknowledgement: Postpone / Snooze / Remind Later
    if any(k in q_lower for k in [
        "പിന്നീട് ഓർമ്മിപ്പിക്കണം", "പിന്നീട് ഓർമ്മിപ്പിക്കൂ", "പിന്നീട് ഓർമ്മിപ്പിക്കുക",
        "പിന്നെ ഓർമ്മിപ്പിക്കണം", "പിന്നെ ഓർമ്മിപ്പിക്കൂ", "പിന്നെ ഓർമ്മിപ്പിക്കുക",
        "കുറച്ചു കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കണം", "കുറച്ചു കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കൂ",
        "കുറച്ച് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കണം", "കുറച്ച് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കൂ",
        "മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്ക", "മണിക്കൂർ കഴിഞ്ഞ് ഓർമ്മിപ്പിക്ക",
        "അരമണിക്കൂർ കഴിഞ്ഞ്", "അര മണിക്കൂർ കഴിഞ്ഞ്",
        "പിന്നീട് കഴിക്കാം", "പിന്നെ കഴിക്കാം", "അൽപം കഴിഞ്ഞ്", "അല്പം കഴിഞ്ഞ്",
        "കുറച്ച് കഴിഞ്ഞ്", "കുറച്ചു കഴിഞ്ഞ്", "ഇപ്പോൾ വേണ്ട", "ഇപ്പൊ വേണ്ട",
        "പിന്നീട്", "പിന്നെ", "ഓർമ്മിപ്പിക്കണം", "ഓർമ്മിപ്പിക്കൂ",
        "remind later", "remind me later", "take later", "will take later", "snooze", "postpone"
    ]) or re.search(r"\b(?:remind|later|snooze)\b.*\b(?:minute|minutes|min|hour|hr)\b", q_lower):
        return "INTENT_ACKNOWLEDGE_POSTPONE"

    # 9. Medication Reminder Acknowledgement: Taken
    has_neg_or_postpone_guard = any(g in q_lower for g in [
        "കഴിച്ചില്ല", "കഴിച്ചിട്ടില്ല", "ഇല്ല", "വേണ്ട", "മറന്നു", "എടുത്തില്ല", "എടുത്തിട്ടില്ല",
        "പറ്റിയില്ല", "കഴിഞ്ഞില്ല", "പിന്നീട്", "പിന്നെ", "ഓർമ്മിപ്പിക്ക", "കഴിക്കാം", "കഴിച്ചോ",
        "not ", "didn't", "haven't", "later", "snooze", "?"
    ])
    if not has_neg_or_postpone_guard and any(k in q_lower for k in [
        "അതെ, മരുന്ന് കഴിച്ചു", "അതെ മരുന്ന് കഴിച്ചു", "അതെ, കഴിച്ചു", "അതെ കഴിച്ചു",
        "ഞാൻ കഴിച്ചുകഴിഞ്ഞു", "ഞാൻ കഴിച്ചു കഴിഞ്ഞു", "ഞാൻ മരുന്ന് കഴിച്ചു",
        "മരുന്ന് കഴിച്ചു", "ഗുളിക കഴിച്ചു", "കഴിച്ചുകഴിഞ്ഞു", "കഴിച്ചു കഴിഞ്ഞു",
        "കഴിച്ചിട്ടുണ്ട്", "കഴിച്ചൂട്ടോ", "കഴിച്ചു", "കഴിച്ച്",
        "എടുത്തിട്ടുണ്ട്", "എടുത്തു", "വിഴുങ്ങി", "ഉവ്വ്",
        "took the medicine", "took medicine", "i took it", "already taken", "taken", "yes took",
        "marunnu kazhichu", "kazhichu"
    ]) or (not has_neg_or_postpone_guard and re.fullmatch(r"\s*(?:അതെ|യെസ്|yes|yeah)\s*[.!]?\s*", q_lower)):
        return "INTENT_ACKNOWLEDGE_TAKEN"

    return "INTENT_GENERAL"


def extract_snooze_minutes(text: Optional[str], default_minutes: int = 10) -> int:
    """
    Extracts requested snooze duration in minutes from Malayalam/English speech.
    Falls back to `default_minutes` when duration is unspecified or unreliable.
    """
    if not text or not text.strip():
        return default_minutes

    lower = text.lower().strip()

    # 1. Explicit numeric hours
    hr_digit = re.search(r"(\d+)\s*(?:മണിക്കൂർ|മണിക്കൂറ|hours?|hrs?)(?=\s|$|[.,!?]|[^\w\u0d00-\u0d7f])", lower)
    if hr_digit:
        val = int(hr_digit.group(1)) * 60
        if 1 <= val <= 180:
            return val

    # 2. Explicit numeric minutes
    min_digit = re.search(r"(\d+)\s*(?:മിനിറ്റ്|മിനിട്ട്|മിനുട്ട്|minutes?|mins?|min)(?=\s|$|[.,!?]|[^\w\u0d00-\u0d7f])", lower)
    if min_digit:
        val = int(min_digit.group(1))
        if 1 <= val <= 180:
            return val

    # 3. Malayalam & English number phrases
    word_map = [
        ("അരമണിക്കൂർ", 30),
        ("അര മണിക്കൂർ", 30),
        ("half an hour", 30),
        ("ഒരു മണിക്കൂർ", 60),
        ("one hour", 60),
        ("രണ്ട് മണിക്കൂർ", 120),
        ("രണ്ടു മണിക്കൂർ", 120),
        ("നാൽപ്പത്തഞ്ച്", 45),
        ("നാല്പത്തഞ്ച്", 45),
        ("മുപ്പത്", 30),
        ("മുപ്പതു", 30),
        ("ഇരുപത്തഞ്ച്", 25),
        ("ഇരുപത്", 20),
        ("ഇരുപതു", 20),
        ("പതിനഞ്ച്", 15),
        ("പതിനഞ്ചു", 15),
        ("പത്ത്", 10),
        ("പത്തു", 10),
        ("അഞ്ച്", 5),
        ("അഞ്ചു", 5),
        ("thirty", 30),
        ("twenty", 20),
        ("fifteen", 15),
        ("ten", 10),
        ("five", 5),
    ]
    for phrase, mins in word_map:
        if phrase in lower:
            return mins

    return default_minutes


def disambiguate_medication_response_with_llm(
    user_msg: str,
    llm_client: Any,
    model_name: str,
    reminder_context: Optional[str] = None,
) -> Tuple[str, Optional[int]]:
    """
    Reuses the existing Gemini LLM client ONLY when rule-based intent detection
    cannot classify an ambiguous natural-language response to a pending reminder.
    Returns: (label, snooze_minutes) where label is one of:
    'TAKEN', 'NOT_TAKEN', 'REMIND_LATER', 'AMBIGUOUS', 'UNRELATED'.
    Never defaults to 'TAKEN'.
    """
    if not llm_client or not user_msg or not user_msg.strip():
        return "AMBIGUOUS", None

    prompt = (
        "Classify the elderly user's Malayalam/English reply to a medication reminder.\n"
        f"Reminder asked: {reminder_context or 'മരുന്ന് കഴിക്കാനുള്ള സമയമായി. കഴിച്ചോ?'}\n"
        f"User reply: {user_msg.strip()}\n\n"
        "Return ONLY valid JSON with keys 'intent' and 'snooze_minutes'.\n"
        "Allowed 'intent' values:\n"
        "- 'TAKEN': user clearly confirms they already took the medication.\n"
        "- 'NOT_TAKEN': user says they have not taken it or cannot take it.\n"
        "- 'REMIND_LATER': user asks to be reminded later / snooze.\n"
        "- 'UNRELATED': ordinary conversation (e.g., food/meals, weather, general chat) NOT about medication.\n"
        "- 'AMBIGUOUS': unclear, garbled STT, or uncertain response.\n"
        "Set 'snooze_minutes' to an integer (1-180) only if REMIND_LATER with a clear duration, else null."
    )
    try:
        import json as _json
        res = llm_client.models.generate_content(
            model=model_name,
            contents=[prompt],
        )
        raw = (getattr(res, "text", "") or "").strip()
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            return "AMBIGUOUS", None
        parsed = _json.loads(m.group(0))
        intent = str(parsed.get("intent", "AMBIGUOUS")).strip().upper()
        if intent not in ("TAKEN", "NOT_TAKEN", "REMIND_LATER", "AMBIGUOUS", "UNRELATED"):
            intent = "AMBIGUOUS"
        mins = parsed.get("snooze_minutes")
        if mins is not None:
            try:
                mins_int = int(mins)
                mins = mins_int if 1 <= mins_int <= 180 else None
            except Exception:
                mins = None
        return intent, mins
    except Exception as exc:
        logger.warning("LLM medication disambiguation fallback: %s", exc)
        return "AMBIGUOUS", None


# =====================================================================
# OCR DIALOGUE RESPONSE BUILDER
# =====================================================================

def build_malayalam_ocr_response(
    extracted: ExtractedMedicineInfo,
    matched: MatchResult,
    prescribed_record: Optional[Dict[str, Any]],
    interactions: List[Dict[str, Any]],
    intent: str,
    user_question: Optional[str] = None,
    is_ambiguous: bool = False,
    candidate_records: Optional[List[Dict[str, Any]]] = None,
    elder_salutation: Optional[str] = None,
) -> Tuple[str, str]:
    """
    Constructs a warm, sweet, culturally respectful Malayalam response
    in Kunchu's grandson voice persona using verified caregiver prescription data.
    Returns: (spoken_reply, confirmation_prompt)
    """
    salutation = elder_salutation or "അപ്പൂപ്പാ"

    # Case 0: Ambiguous match between multiple prescribed medicines
    if is_ambiguous and candidate_records:
        candidate_labels = [f"{c.get('name')} ({c.get('dosage')})" for c in candidate_records if c.get('name')]
        names_str = ", ".join(candidate_labels)
        confirmation_prompt = f"ഈ മരുന്നുകളിൽ ഏതാണ് ഉദ്ദേശിച്ചത് എന്ന് സ്ഥിരീകരിക്കാമോ? {names_str}"
        reply = (
            f"{salutation}, കുറിപ്പടിയിൽ {names_str} എന്നീ മരുന്നുകൾ കാണുന്നുണ്ട്. "
            "ഇതിൽ ഏത് മരുന്നിനെക്കുറിച്ചാണ് അറിയേണ്ടത് എന്ന് ദയവായി പറയാമോ? തെറ്റായ അളവ് ഞാൻ ഒരിക്കലും പറയില്ല!"
        )
        return reply, confirmation_prompt

    # Case 1: Unclear / No readable text or weak match
    if not matched.is_confident or not matched.medicine:
        if prescribed_record and prescribed_record.get("name"):
            # Prescribed record was matched directly from extracted text
            med_name = prescribed_record["name"]
        elif extracted.medicine_name and len(extracted.medicine_name) >= 3:
            candidate = extracted.medicine_name
            confirmation_prompt = f"ഈ മരുന്നിന്റെ പേര് {candidate} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ?"
            reply = (
                f"{salutation}, ഫോട്ടോയിൽ നിന്ന് പൂർണ്ണമായി വ്യക്തമായില്ല. എങ്കിലും ഇത് {candidate} ആണെന്ന് തോന്നുന്നു. "
                f"ഈ മരുന്നിന്റെ പേര് {candidate} എന്നാണോ എന്ന് ദയവായി സ്ഥിരീകരിക്കാമോ? "
                "അല്ലെങ്കിൽ കുറച്ചുകൂടി വ്യക്തമായി പേര് കാണുന്ന ഒരു ഫോട്ടോ എടുത്തുതരാമോ?"
            )
            return reply, confirmation_prompt
        else:
            confirmation_prompt = "മരുന്നിന്റെ പേര് വ്യക്തമായി കാണാൻ കഴിയുന്നില്ല. ദയവായി വ്യക്തമായ ഫോട്ടോ നൽകുക."
            reply = (
                f"ക്ഷമിക്കണം {salutation}, ഫോട്ടോയിലെ മരുന്നിന്റെ പേര് വ്യക്തമായി വായിക്കാൻ കഴിഞ്ഞില്ല. "
                "ദയവായി മരുന്നിന്റെ പേര് പറയുകയോ അല്ലെങ്കിൽ വെളിച്ചമുള്ള സ്ഥലത്ത് വെച്ച് കുറച്ചുകൂടി വ്യക്തമായ ഒരു ഫോട്ടോ എടുത്ത് നൽകുകയോ ചെയ്യാമോ? "
                "ഞാൻ സഹായിക്കാം!"
            )
            return reply, confirmation_prompt
    else:
        med = matched.medicine
        med_name = med.name

    # Determine display name and instructions
    prescribed_name = prescribed_record.get("name") if prescribed_record else None
    display_name = prescribed_name or med_name
    strength_info = (prescribed_record.get("dosage") if prescribed_record else None) or \
                    extracted.strength or \
                    (med.common_strengths[0] if (matched.medicine and med.common_strengths) else "")
    dosage_form = extracted.dosage_form or (med.dosage_forms[0] if (matched.medicine and med.dosage_forms) else "മരുന്ന്")
    confirmation_prompt = f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ?"

    # Case 2: Intent-based accurate response using caregiver prescription
    if intent == "INTENT_PURPOSE":
        summary = (matched.medicine.malayalam_summary if matched.medicine else None) or \
                  f"{display_name} എന്നത് രോഗശമനത്തിനായുള്ള മരുന്നാണ്."
        reply = (
            f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
            f"{summary} "
            "ഡോക്ടർ നിർദേശിച്ചതുപോലെ കൃത്യമായി ഇത് കഴിക്കണം കേട്ടോ!"
        )

    elif intent == "INTENT_TIMING":
        if prescribed_record and (prescribed_record.get("schedules") or prescribed_record.get("times") or prescribed_record.get("instructions") or prescribed_record.get("diet")):
            timing_body = format_schedule_timing_malayalam(prescribed_record, display_name)
            reply = (
                f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
                f"{timing_body}"
            )
        elif not prescribed_record:
            precaution = build_unprescribed_precautionary_statement(display_name, salutation)
            reply = (
                f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
                f"{precaution}"
            )
        else:
            reply = (
                f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
                "ഈ മരുന്ന് എപ്പോഴാണ് കഴിക്കേണ്ടതെന്ന സമയം കെയർഗിവർ നൽകിയ വിവരങ്ങളിൽ ലഭ്യമല്ല. "
                "സമയം കൃത്യമായി മനസ്സിലാക്കാൻ ദയവായി കെയർഗിവറോടോ ഡോക്ടറോടോ ചോദിക്കുമല്ലോ."
            )

    elif intent == "INTENT_DOSE":
        if prescribed_record and prescribed_record.get("dosage"):
            prescribed_dose = prescribed_record.get("dosage")
            instr = prescribed_record.get("instructions") or prescribed_record.get("diet")
            instr_tr = translate_meal_relation_to_malayalam(instr) if instr else ""
            instr_str = f" ({instr_tr})" if instr_tr else ""
            reply = (
                f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
                f"കെയർഗിവർ നൽകിയ കുറിപ്പടി പ്രകാരം ഡോസ്: {prescribed_dose} ആണ്{instr_str}. "
                "ഡോക്ടർ നിർദേശിച്ച ഈ അളവിൽ മാത്രമേ കഴിക്കാവൂ കേട്ടോ!"
            )
        elif not prescribed_record:
            precaution = build_unprescribed_precautionary_statement(display_name, salutation)
            reply = (
                f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
                f"{precaution}"
            )
        else:
            reply = (
                f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
                "ഈ മരുന്നിന്റെ കൃത്യമായ അളവ് കെയർഗിവർ നൽകിയ കുറിപ്പടിയിൽ ലഭ്യമല്ല. "
                "തെറ്റായ അളവ് ഞാൻ ഒരിക്കലും പറയില്ല. ദയവായി കെയർഗിവറോടോ ഡോക്ടറോടോ ചോദിച്ച് കൃത്യമായ അളവ് ഉറപ്പുവരുത്തുക കേട്ടോ!"
            )

    elif intent == "INTENT_SIDE_EFFECT":
        warnings = (matched.medicine.warnings if matched.medicine else None) or \
                   "എന്തെങ്കിലും ബുദ്ധിമുട്ടുകൾ ഉണ്ടായാൽ ഡോക്ടറെ ഉടൻ അറിയിക്കുക."
        reply = (
            f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
            f"ശ്രദ്ധിക്കേണ്ട കാര്യങ്ങൾ: {warnings} "
            "ശരീരത്തിന് എന്തെങ്കിലും അസ്വസ്ഥത തോന്നിയാൽ ഒട്ടും മടിക്കാതെ വീട്ടുകാരെയോ ഡോക്ടറെയോ അറിയിക്കണം കേട്ടോ!"
        )

    elif intent == "INTENT_INTERACTION":
        if interactions:
            top = interactions[0]
            sev = top.get("severity")
            sev_str = f" (തീവ്രത: {sev})" if sev else ""
            effect_mal = top.get("description") or top.get("effect") or "പ്രശ്നങ്ങൾ ഉണ്ടായേക്കാം"
            other_name = top.get("matched_current_medicine") or (
                top.get("drug_a") if top.get("drug_a", "").lower() != display_name.lower() else top.get("drug_b")
            )
            reply = (
                f"ശ്രദ്ധിക്കണേ {salutation}! ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? "
                f"നിങ്ങൾ കഴിക്കുന്ന {other_name} മരുന്നുമായി ഇത് ഒരുമിച്ച് കഴിക്കുമ്പോൾ ഇടപെടൽ ഉണ്ടാകാൻ സാധ്യതയുണ്ട്{sev_str}: {effect_mal}. "
                "അതുകൊണ്ട് ഡോക്ടറോട് അല്ലെങ്കിൽ ഫാർമസിസ്റ്റിനോട് ചോദിക്കാതെ ഇത് തുടങ്ങരുത് കേട്ടോ!"
            )
        else:
            reply = (
                f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
                "ലഭ്യമായ ഡാറ്റാബേസിൽ നിങ്ങളുടെ മറ്റ് മരുന്നുകളുമായി അറിയപ്പെടുന്ന ഇടപെടലുകൾ ഒന്നും കണ്ടെത്തിയിട്ടില്ല. "
                "എന്നാൽ ഇത് പൂർണ്ണമായും സുരക്ഷിതമാണെന്ന് ഉറപ്പിക്കാനാകാത്തതിനാൽ ഡോക്ടറോടോ ഫാർമസിസ്റ്റിനോടോ ചോദിച്ച ശേഷം മാത്രം കഴിക്കൂ."
            )

    else:
        # INTENT_GENERAL
        summary = (matched.medicine.malayalam_summary if matched.medicine else None) or \
                  f"{display_name} ({matched.medicine.common_uses if matched.medicine else 'ആരോഗ്യ സംരക്ഷണ മരുന്ന്'})."
        dose_phrase = f" കുറിപ്പടിയിലെ അളവ്: {prescribed_record['dosage']}." if (prescribed_record and prescribed_record.get('dosage')) else ""
        reply = (
            f"ഈ മരുന്നിന്റെ പേര് {display_name} എന്നാണോ? ദയവായി സ്ഥിരീകരിക്കാമോ? "
            f"{summary}{dose_phrase} "
            f"ഇതിനെക്കുറിച്ച് മറ്റെന്തെങ്കിലും അറിയണമെന്നുണ്ടോ {salutation}?"
        )

    return reply, confirmation_prompt


# =====================================================================
# OCR IMAGE ANALYSIS ENDPOINT
# =====================================================================

@router.post("/analyze")
async def analyze_medicine_image(
    file: UploadFile = File(...),
    question: Optional[str] = Form(None),
    elder_id: Optional[str] = Form("default_elder"),
    session_id: Optional[str] = Form(None),
    message_id: Optional[str] = Form(None),
    interaction_source: Optional[str] = Form("ocr"),
    authorization: Optional[str] = Header(None),
):
    """
    Analyzes an uploaded medicine package/label photo using PaddleOCR.
    Extracts medicine name, strength, dosage form, matches clinical knowledge,
    checks elder's prescribed records in SQLite, performs DDI check,
    and returns a warm, complete Malayalam response with speech synthesis audio.
    """
    # 1. Validation: File size & Content
    image_bytes = await file.read()
    if len(image_bytes) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="അപ്‌ലോഡ് ചെയ്ത ഫയൽ ശൂന്യമാണ്."
        )
    if len(image_bytes) > MAX_IMAGE_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ചിത്രത്തിന്റെ വലിപ്പം വളരെ കൂടുതലാണ് (പരമാവധി 10MB)."
        )

    filename = file.filename or "uploaded_image.jpg"
    ext = os.path.splitext(filename)[1].lower()

    # Check magic bytes for standard images: JPEG (\xff\xd8), PNG (\x89PNG), WEBP (RIFF....WEBP), BMP (BM)
    is_valid_image = (
        image_bytes.startswith(b"\xff\xd8") or
        image_bytes.startswith(b"\x89PNG") or
        (image_bytes.startswith(b"RIFF") and b"WEBP" in image_bytes[:16]) or
        image_bytes.startswith(b"BM") or
        ext in ALLOWED_EXTENSIONS or
        (file.content_type and file.content_type in ALLOWED_MIME_TYPES)
    )
    if not is_valid_image:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ചിത്രത്തിന്റെ ഫോർമാറ്റ് അനുയോജ്യമല്ല. JPG, PNG, WEBP ഫോർമാറ്റുകൾ മാത്രം അപ്‌ലോഡ് ചെയ്യുക."
        )

    active_elder = (elder_id or "default_elder").strip()
    active_session = (session_id or f"session_{datetime.now(timezone.utc).strftime('%Y%m%d')}").strip()

    # Enforce authorization if token is provided
    if authorization and authorization.startswith("Bearer "):
        try:
            try:
                from auth.security import decode_access_token
            except ImportError:
                from backend.auth.security import decode_access_token
            token_str = authorization.split(" ", 1)[1]
            token_payload = decode_access_token(token_str)
            if token_payload and token_payload.get("sub"):
                token_elder_id = token_payload["sub"]
                if elder_id and elder_id != "default_elder" and elder_id != token_elder_id:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Access forbidden: cannot access another elder's medication records."
                    )
                active_elder = token_elder_id
        except HTTPException:
            raise
        except Exception as auth_err:
            logger.warning("Token verification warning: %s", auth_err)

    try:
        # 3. PaddleOCR Recognition
        ocr_result = default_ocr_service.recognize(image_bytes, apply_preprocessing=True)
        full_text = ocr_result.get("text", "")
        detections = ocr_result.get("detections", [])

        # 4. Medicine Info Extraction
        extracted = default_medicine_extractor.extract(detections, full_text)

        # 5. Clinical Knowledge Matching
        query_candidate = extracted.medicine_name or full_text
        match_result = default_medicine_db.search(query_candidate)

        # 6. Retrieve Elder's Prescribed Medications from Central DB
        prescribed_record = None
        is_ambiguous = False
        candidate_records = []
        existing_medicines = []
        try:
            db = get_central_db()
            meds_list = db.get_medicines(active_elder)
            for m in meds_list:
                existing_medicines.append(m.name)

            # Match detected medicine against elder's prescribed medicines
            prescribed_record, is_ambiguous, candidate_records = match_prescribed_medicines(
                extracted_name=extracted.medicine_name or query_candidate,
                clinical_med=match_result.medicine,
                prescribed_meds=meds_list,
                extracted_strength=extracted.strength,
                extracted_form=extracted.dosage_form,
            )
        except Exception as db_err:
            logger.warning("Error fetching and matching elder prescribed medications: %s", db_err)

        # 7. Drug-Drug Interaction (DDI) Check
        interactions = []
        target_med_for_ddi = match_result.medicine.generic_name if (match_result.medicine and match_result.medicine.generic_name) else (match_result.medicine.name if match_result.medicine else (prescribed_record["name"] if prescribed_record else None))
        if target_med_for_ddi:
            try:
                interactions = check_interactions(target_med_for_ddi, existing_medicines)
            except Exception as ddi_err:
                logger.warning("Error running DDI check: %s", ddi_err)

        # Get elder salutation for personalized addressing
        elder_salutation = "അപ്പൂപ്പാ"
        try:
            db = get_central_db()
            e_profile = db.get_elder_by_id(active_elder)
            if e_profile:
                gender = (e_profile.gender or "").lower()
                if gender == "female":
                    elder_salutation = "അമ്മൂമ്മേ"
                elif gender == "male":
                    elder_salutation = "അപ്പൂപ്പാ"
                else:
                    elder_salutation = "പ്രിയപ്പെട്ടവരേ"
        except Exception:
            pass

        # 8. Detect Intent and Build Malayalam Dialogue
        intent = detect_medicine_intent(question)
        spoken_response, confirmation_prompt = build_malayalam_ocr_response(
            extracted=extracted,
            matched=match_result,
            prescribed_record=prescribed_record,
            interactions=interactions,
            intent=intent,
            user_question=question,
            is_ambiguous=is_ambiguous,
            candidate_records=candidate_records,
            elder_salutation=elder_salutation,
        )

        # 9. Store Active Context for Multi-turn Follow-up Conversations
        context_key = f"{active_elder}_{active_session}"
        active_ocr_contexts[context_key] = {
            "matched_medicine": match_result.medicine.name if match_result.medicine else (prescribed_record["name"] if prescribed_record else extracted.medicine_name),
            "generic_name": match_result.medicine.generic_name if match_result.medicine else None,
            "extracted": extracted.to_dict(),
            "prescribed_record": prescribed_record,
            "is_ambiguous": is_ambiguous,
            "candidate_records": candidate_records,
            "interactions": interactions,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        # 10. Generate Audio URL for instant playback
        from main import audio_data_cache, tts_text_cache, _generate_tts_audio
        audio_id = hashlib.sha256(spoken_response.encode("utf-8")).hexdigest()[:16]
        tts_text_cache[audio_id] = spoken_response
        audio_url = f"/api/tts/stream/{audio_id}"

        try:
            audio_bytes = await _generate_tts_audio(spoken_response)
            audio_data_cache[audio_id] = audio_bytes
        except Exception as tts_err:
            logger.warning("Pre-generating OCR audio warning: %s", tts_err)

        # 11. Persist OCR interaction messages & update interaction_sessions
        now_iso = datetime.now(timezone.utc).isoformat()
        ocr_assistant_id = (
            f"{message_id}_a"
            if message_id
            else f"msg_{active_elder}_{active_session}_ocr_{audio_id}_a"
        )
        try:
            from backend.database.schemas import ChatMessageRecord, MessageRole
            db = get_central_db()
            ocr_meta = {
                "interaction_type": "user_initiated",
                "interaction_source": interaction_source or "ocr",
            }
            if message_id:
                user_prompt_text = f"📷 {question.strip()}" if question and question.strip() else "📷 ഈ മരുന്ന് ഏതാണ്? എന്തിനുള്ളതാണ്?"
                db.save_chat_message(ChatMessageRecord(
                    id=message_id,
                    elder_id=active_elder,
                    session_id=active_session,
                    role=MessageRole.USER,
                    text=user_prompt_text,
                    timestamp=now_iso,
                    metadata=ocr_meta,
                ))
            db.save_chat_message(ChatMessageRecord(
                id=ocr_assistant_id,
                elder_id=active_elder,
                session_id=active_session,
                role=MessageRole.ASSISTANT,
                text=spoken_response,
                audio_url=audio_url,
                timestamp=now_iso,
                metadata=ocr_meta,
            ))
        except Exception as persist_err:
            logger.warning("Failed to record OCR interaction session: %s", persist_err)

        return {
            "success": True,
            "response": spoken_response,
            "reply": spoken_response,
            "text": spoken_response,
            "spoken_response": spoken_response,
            "audio_url": audio_url,
            "message_id": ocr_assistant_id,
            "ocr_text": full_text,
            "extracted_info": extracted.to_dict(),
            "matched_medicine": {
                "name": match_result.medicine.name,
                "generic_name": match_result.medicine.generic_name,
                "brand_names": match_result.medicine.brand_names,
                "dosage_forms": match_result.medicine.dosage_forms,
                "common_strengths": match_result.medicine.common_strengths,
                "manufacturer": match_result.medicine.manufacturer,
                "common_uses": match_result.medicine.common_uses,
                "malayalam_summary": match_result.medicine.malayalam_summary,
                "instructions": match_result.medicine.instructions,
                "warnings": match_result.medicine.warnings,
            } if match_result.medicine else ({"name": prescribed_record["name"], "dosage": prescribed_record["dosage"]} if prescribed_record else None),
            "match_confidence": match_result.match_confidence,
            "is_confident": match_result.is_confident,
            "prescribed_info": prescribed_record,
            "is_ambiguous": is_ambiguous,
            "candidate_records": candidate_records,
            "interactions": interactions,
            "intent": intent,
            "confirmation_prompt": confirmation_prompt,
            "session_id": active_session,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    except Exception as exc:
        logger.error("OCR analysis failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"ചിത്രം പരിശോധിക്കുന്നതിൽ തടസ്സം നേരിട്ടു: {exc}"
        )
