"""
Deterministic Drug-Drug Interaction (DDI) Service for ElderCare Copilot.

Reads directly from the existing local SQLite database (`database/ddi.db`)
in read-only mode without modifying, recreating, or overwriting any tables
or records. Independent of Gemini so interaction detection is deterministic.
"""

from __future__ import annotations

import difflib
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger("backend.ddi_service")

DEFAULT_DDI_DB_PATH = Path(__file__).resolve().parent.parent.parent / "database" / "ddi.db"

SEVERITY_ORDER: Dict[str, int] = {
    "high": 0,
    "moderate": 1,
    "low": 2,
}

# Preserve all aliases from original ddi_checker.py and expand with clinical
# generic/brand/Malayalam mappings present in the ElderCare repository.
CANONICAL_MEDICINE_ALIASES: Dict[str, List[str]] = {
    "paracetamol": [
        "paracetamol", "acetaminophen", "tylenol", "dolo", "calpol",
        "crocin", "pacimol", "pcm",
        "പാരസെറ്റമോൾ", "പാരസെറ്റമോളിന്", "പാരസിറ്റമോൾ", "ഡോളോ", "കാൽപോൾ",
    ],
    "ibuprofen": [
        "ibuprofen", "ibuprofen tablet", "brufen", "advil", "combiflam",
        "ഐബുപ്രോഫെൻ", "ഐബുപ്രോഫെന്", "ബ്രൂഫെൻ",
    ],
    "warfarin": [
        "warfarin", "warfarin tablet", "coumadin", "warf",
        "വാർഫാരിൻ", "വാർഫാരിന്",
    ],
    "aspirin": [
        "aspirin", "acetylsalicylic acid", "ecosprin", "disprin",
        "ആസ്പിരിൻ", "ആസ്പിരിന്", "എക്കോസ്പിരിൻ",
    ],
    "simvastatin": [
        "simvastatin", "zocor", "simvotin",
        "സിംവാസ്റ്റാറ്റിൻ", "സിംവാസ്റ്റാറ്റിന്",
    ],
    "clarithromycin": [
        "clarithromycin", "claribid", "biaxin", "klacid",
        "ക്ലാരിത്രോമൈസിൻ", "ക്ലാരിത്രോമൈസിന്",
    ],
    "metformin": [
        "metformin", "glycomet", "glucophage", "obimet",
        "മെറ്റ്ഫോർമിൻ", "മെറ്റ്ഫോർമിന്", "ഗ്ലൈക്കോമെറ്റ്",
    ],
    "cimetidine": [
        "cimetidine", "tagamet",
        "സിമെറ്റിഡിൻ", "സിമെറ്റിഡിന്",
    ],
    "atorvastatin": [
        "atorvastatin", "atorva", "lipitor", "storvas", "tonact",
        "അറ്റോർവാസ്റ്റാറ്റിൻ", "അറ്റോർവാസ്റ്റാറ്റിന്", "അറ്റോർവ",
    ],
    "amlodipine": [
        "amlodipine", "amlong", "stamlo", "norvasc", "amlodac",
        "ആംലോഡിപൈൻ", "ആംലോഡിപൈന്", "ആംലോങ്",
    ],
    "telmisartan": [
        "telmisartan", "telma", "telmikind", "telvas", "telsartan",
        "ടെൽമിസാർട്ടൻ", "ടെൽമിസാർട്ടന്", "ടെൽമ",
    ],
    "cetirizine": [
        "cetirizine", "cetzine", "zyrtec", "alerid", "okacet",
        "സെറ്റിറിസിൻ", "സെറ്റിറിസിന്", "സെറ്റിറൈസിൻ", "സെറ്റ്സിൻ",
    ],
    "pantoprazole": [
        "pantoprazole", "pan", "pan-d", "pantocid", "pantodac",
        "പാൻ്റോപ്രസോൾ", "പാൻടോപ്രാസോൾ", "പാൻടോപ്രസോൾ", "പാൻ",
    ],
    "azithromycin": [
        "azithromycin", "azithral", "azee", "zady", "azax",
        "അസിത്രോമൈസിൻ", "അസിത്രോമൈസിന്",
    ],
    "amoxicillin": [
        "amoxicillin", "augmentin", "moxikind-cv", "clavam", "novamox",
        "അമോക്സിസില്ലിൻ", "ഓഗ്മെന്റിൻ",
    ],
    "losartan": [
        "losartan", "losacar", "repace", "tozaar", "cozaar",
        "ലൊസാർട്ടൻ", "ലൊസാർട്ടന്",
    ],
    "diclofenac": [
        "diclofenac", "voveran", "dynapar", "volini",
        "ഡിക്ലോഫെനാക്", "വൊവെറാൻ",
    ],
    "omeprazole": [
        "omeprazole", "omez", "prilosec",
        "ഒമിപ്രസോൾ",
    ],
}

# Flat lookup from normalized alias -> canonical generic name
ALIASES: Dict[str, str] = {
    "tylenol": "paracetamol",
    "acetaminophen": "paracetamol",
    "ibuprofen tablet": "ibuprofen",
    "warfarin tablet": "warfarin",
}
for _canonical, _alias_list in CANONICAL_MEDICINE_ALIASES.items():
    for _alias in _alias_list:
        ALIASES[_alias.lower().strip()] = _canonical

# Generic category / symptom words that are ambiguous if asked without a drug name
AMBIGUOUS_MEDICINE_TERMS: Set[str] = {
    "painkiller", "pain killer", "blood thinner", "antibiotic", "antacid",
    "cholesterol medicine", "pressure medicine", "bp medicine", "bp tablet",
    "sugar medicine", "sugar tablet", "diabetes medicine", "fever tablet",
    "allergy tablet", "new medicine", "new tablet", "other medicine",
    "വേദന ഗുളിക", "വേദനയ്ക്കുള്ള മരുന്ന്", "പ്രഷർ മരുന്ന്", "പ്രഷർ ഗുളിക",
    "ബിപി മരുന്ന്", "ഷുഗർ മരുന്ന്", "ഷുഗർ ഗുളിക", "പനി മരുന്ന്", "പനി ഗുളിക",
    "ഗ്യാസ് ഗുളിക", "ഗ്യാസ് മരുന്ന്", "പുതിയ മരുന്ന്", "പുതിയ ഗുളിക",
    "മറ്റൊരു മരുന്ന്", "ഈ മരുന്ന്", "മരുന്ന്", "ഗുളിക",
}

# Common non-medicine English/Malayalam tokens that may appear around medicine verbs
_NON_MEDICINE_STOPWORDS: Set[str] = {
    "this", "that", "these", "those", "it", "them", "medicine", "medicines",
    "medication", "medications", "tablet", "tablets", "pill", "pills",
    "capsule", "capsules", "syrup", "drug", "drugs", "dose", "dosage",
    "other", "another", "new", "my", "current", "existing", "daily",
    "regular", "prescribed", "doctor", "caregiver", "safe", "together",
    "with", "along", "and", "or", "can", "could", "should", "may", "will",
    "take", "taking", "start", "starting", "combine", "combining", "mix",
    "interact", "interaction", "interactions", "please", "tell", "check",
    "about", "for", "from", "have", "having", "use", "using", "what", "when",
    "which", "any", "something", "anything", "ok", "okay", "fine", "good",
    "bad", "harmful", "dangerous", "called", "named", "also", "too",
    "മരുന്ന്", "മരുന്നുകൾ", "മരുന്നുകളുടെ", "മരുന്നിനൊപ്പം", "മരുന്നുമായി",
    "ഗുളിക", "ഗുളികകൾ", "ഗുളികയുമായി", "പുതിയ", "മറ്റൊരു", "മറ്റ്", "ഈ", "ആ", "എന്റെ",
    "കൂടെ", "ഒപ്പം", "ഒരുമിച്ച്", "ചേർത്ത്", "കഴിക്കാമോ", "കഴിച്ചാൽ", "കുഴപ്പമുണ്ടോ",
    "കുഴപ്പം", "പ്രശ്നമുണ്ടോ", "പ്രശ്നം", "സുരക്ഷിതമാണോ", "രണ്ട്", "രണ്ടും", "കൂടി",
    "എനിക്ക്", "ഞാൻ", "എന്തെങ്കിലും", "ഒരു",
}

_SALT_WORDS_RE = re.compile(
    r"\b(?:sodium|potassium|hydrochloride|hcl|calcium|besylate|besilate|"
    r"maleate|tartrate|succinate|fumarate|mesylate|citrate|phosphate|"
    r"sulfate|sulphate|acetate|monohydrate|dihydrate)\b",
    re.IGNORECASE,
)

_DOSAGE_PREFIX_RE = re.compile(
    r"^(?:tab(?:\.|\s+)|tablet(?:\.|\s+)|cap(?:\.|\s+)|capsule(?:\.|\s+)|"
    r"syr(?:\.|\s+)|syrup(?:\.|\s+)|inj(?:\.|\s+))"
)

_DOSAGE_FORM_WORDS_RE = re.compile(
    r"\b(?:tablets?|tabs?|capsules?|caps?|syrups?|suspension|injections?|inj|"
    r"drops?|cream|ointment|gel|solution|sr|xr|er|cr|dr|mr)\b",
    re.IGNORECASE,
)

_PHARMACOPOEIA_RE = re.compile(r"\b(?:i\.?p\.?|b\.?p\.?|u\.?s\.?p\.?)\b", re.IGNORECASE)

_STRENGTH_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|µg|ug|g|gm|ml|iu|%)\b",
    re.IGNORECASE,
)


class DDIDatabaseError(Exception):
    """Raised when the local DDI SQLite database cannot be opened or queried."""


@dataclass
class DDICheckResult:
    """Structured deterministic result from a DDI check."""

    status: str
    # Status values:
    # - "interaction_found"
    # - "no_interaction"
    # - "no_current_meds"
    # - "unclear_medicine"
    # - "unknown_medicine"
    # - "ambiguous_medicine"
    # - "meds_unavailable"
    # - "db_error"
    queried_medicine: Optional[str] = None
    normalized_medicine: Optional[str] = None
    current_medicines: List[str] = field(default_factory=list)
    interactions: List[Dict[str, Any]] = field(default_factory=list)
    suggestions: List[str] = field(default_factory=list)
    ambiguous_candidates: List[str] = field(default_factory=list)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "queried_medicine": self.queried_medicine,
            "normalized_medicine": self.normalized_medicine,
            "current_medicines": list(self.current_medicines),
            "interactions": list(self.interactions),
            "suggestions": list(self.suggestions),
            "ambiguous_candidates": list(self.ambiguous_candidates),
            "error": self.error,
        }


def _strip_tokens_for_matching(name: str) -> str:
    """Strips strengths, dosage forms, pharmacopoeia tags, salts, and punctuation."""
    if not name:
        return ""
    cleaned = name.lower().strip()
    cleaned = _DOSAGE_PREFIX_RE.sub("", cleaned)
    cleaned = _STRENGTH_RE.sub(" ", cleaned)
    cleaned = _DOSAGE_FORM_WORDS_RE.sub(" ", cleaned)
    cleaned = _PHARMACOPOEIA_RE.sub(" ", cleaned)
    cleaned = _SALT_WORDS_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[^\w\s-]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def normalize_medicine_name(name: str) -> str:
    """
    Normalizes a medicine name using existing ddi_checker rules extended with
    dosage-form/salt stripping and known generic/brand/Malayalam alias mapping.
    """
    if not name:
        return ""

    raw_lower = re.sub(r"\s+", " ", name.lower().strip())
    if raw_lower in ALIASES:
        return ALIASES[raw_lower]

    # Original ddi_checker strength-only pass for exact alias compatibility (e.g. "warfarin tablet")
    basic = re.sub(r"\b\d+(\.\d+)?\s*(mg|mcg|g|ml)\b", "", raw_lower)
    basic = re.sub(r"\s+", " ", basic).strip()
    if basic in ALIASES:
        return ALIASES[basic]

    stripped = _strip_tokens_for_matching(raw_lower)
    if not stripped:
        return ""
    if stripped in ALIASES:
        return ALIASES[stripped]

    # Also check token-level alias match (e.g., "tab ecosprin 75mg" -> "ecosprin" -> "aspirin")
    for token in stripped.split():
        if token in ALIASES:
            return ALIASES[token]

    return stripped


def _get_readonly_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """
    Opens the existing DDI SQLite database in strict read-only mode.
    Verifies the database file exists and contains the `drug_interactions` table.
    """
    target_path = Path(db_path) if db_path is not None else DEFAULT_DDI_DB_PATH
    if not target_path.exists() or not target_path.is_file():
        raise DDIDatabaseError(f"DDI database not found at {target_path}")

    uri = f"file:{target_path.resolve().as_posix()}?mode=ro"
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        table_row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='drug_interactions'"
        ).fetchone()
        if not table_row:
            conn.close()
            raise DDIDatabaseError("Required table 'drug_interactions' missing in DDI database.")
        return conn
    except DDIDatabaseError:
        if conn is not None:
            conn.close()
        raise
    except sqlite3.Error as exc:
        if conn is not None:
            conn.close()
        raise DDIDatabaseError(f"Failed to read DDI database: {exc}") from exc


def get_known_ddi_drugs(db_path: Optional[Path] = None) -> Set[str]:
    """Returns all normalized drug identifiers stored in `drug_interactions`."""
    conn = _get_readonly_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT DISTINCT LOWER(drug_a) AS a, LOWER(drug_b) AS b FROM drug_interactions"
        ).fetchall()
        drugs: Set[str] = set()
        for row in rows:
            if row["a"]:
                drugs.add(normalize_medicine_name(row["a"]))
            if row["b"]:
                drugs.add(normalize_medicine_name(row["b"]))
        return drugs
    except sqlite3.Error as exc:
        raise DDIDatabaseError(f"Failed to query known DDI drugs: {exc}") from exc
    finally:
        conn.close()


def _get_all_recognized_medicines(
    db_drugs: Set[str],
    existing_medicines: Iterable[str],
) -> Set[str]:
    recognized: Set[str] = set(CANONICAL_MEDICINE_ALIASES.keys()) | set(db_drugs)
    for med in existing_medicines:
        norm = normalize_medicine_name(med)
        if norm:
            recognized.add(norm)
    return recognized


def _find_fuzzy_suggestions(
    normalized_query: str,
    recognized_drugs: Set[str],
) -> List[str]:
    """Suggests close known medicine names for likely misspellings without auto-assuming."""
    if not normalized_query or len(normalized_query) < 3 or not normalized_query.isascii():
        return []

    search_pool: Dict[str, str] = {}
    for canonical in recognized_drugs:
        search_pool[canonical] = canonical
    for alias, canonical in ALIASES.items():
        if alias.isascii() and len(alias) >= 4:
            search_pool[alias] = canonical

    scored: List[Tuple[float, str]] = []
    for term, canonical in search_pool.items():
        ratio = difflib.SequenceMatcher(None, normalized_query, term).ratio()
        if ratio >= 0.72:
            scored.append((ratio, canonical))

    scored.sort(key=lambda item: item[0], reverse=True)
    suggestions: List[str] = []
    for _, canonical in scored:
        label = canonical.title()
        if label not in suggestions:
            suggestions.append(label)
        if len(suggestions) >= 2:
            break
    return suggestions


def find_interaction(
    drug1: str,
    drug2: str,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """
    Looks up an interaction between two medicine names symmetrically in `drug_interactions`.
    Raises DDIDatabaseError if the DDI database is unavailable or corrupted.
    """
    a = normalize_medicine_name(drug1)
    b = normalize_medicine_name(drug2)
    if not a or not b or a == b:
        return None

    conn = _get_readonly_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT id, drug_a, drug_b, severity, effect, description, recommendation, source
            FROM drug_interactions
            WHERE
                (LOWER(drug_a) = ? AND LOWER(drug_b) = ?)
                OR
                (LOWER(drug_a) = ? AND LOWER(drug_b) = ?)
            LIMIT 1
            """,
            (a, b, b, a),
        ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        raise DDIDatabaseError(f"Failed querying drug_interactions: {exc}") from exc
    finally:
        conn.close()


def check_interactions(
    new_medicine: str,
    existing_medicines: Iterable[str],
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """
    Checks `new_medicine` against every medicine in `existing_medicines`,
    returning all matching interaction rows sorted by severity (High -> Moderate -> Low).
    Raises DDIDatabaseError on SQLite / database failures.
    """
    a = normalize_medicine_name(new_medicine)
    if not a:
        return []

    conn = _get_readonly_connection(db_path)
    try:
        results: List[Dict[str, Any]] = []
        seen_keys: Set[Tuple[str, str, str]] = set()

        for existing in existing_medicines:
            if not existing or not str(existing).strip():
                continue
            b = normalize_medicine_name(str(existing))
            if not b or a == b:
                continue

            rows = conn.execute(
                """
                SELECT id, drug_a, drug_b, severity, effect, description, recommendation, source
                FROM drug_interactions
                WHERE
                    (LOWER(drug_a) = ? AND LOWER(drug_b) = ?)
                    OR
                    (LOWER(drug_a) = ? AND LOWER(drug_b) = ?)
                """,
                (a, b, b, a),
            ).fetchall()

            for row in rows:
                item = dict(row)
                drug_a_l = (item.get("drug_a") or "").lower()
                drug_b_l = (item.get("drug_b") or "").lower()
                pair_key = tuple(sorted([drug_a_l, drug_b_l])) + (b,)
                if pair_key in seen_keys:
                    continue
                seen_keys.add(pair_key)

                other_db_drug = item.get("drug_b") if drug_a_l == a else item.get("drug_a")
                item["queried_medicine"] = new_medicine
                item["matched_current_medicine"] = str(existing).strip()
                item["interacting_drug"] = other_db_drug or str(existing).strip()
                results.append(item)

        results.sort(
            key=lambda item: SEVERITY_ORDER.get((item.get("severity") or "").lower(), 99)
        )
        return results
    except sqlite3.Error as exc:
        raise DDIDatabaseError(f"Failed checking interactions: {exc}") from exc
    finally:
        conn.close()


def extract_medicine_from_interaction_query(
    query_text: str,
    existing_medicines: Iterable[str] = (),
    active_ocr_medicine: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Tuple[Optional[str], bool, List[str]]:
    """
    Extracts the newly queried medicine name from a user interaction question.

    Returns:
        (extracted_medicine_name, is_ambiguous, candidates)
    """
    if not query_text or not query_text.strip():
        return active_ocr_medicine, False, []

    q_clean = query_text.strip()
    q_lower = q_clean.lower()
    existing_norms = {normalize_medicine_name(m) for m in existing_medicines if m and normalize_medicine_name(m)}

    # Gather recognized aliases (longest first to avoid partial substring hits)
    known_aliases: List[Tuple[str, str]] = sorted(
        ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True
    )

    try:
        db_drugs = get_known_ddi_drugs(db_path)
    except DDIDatabaseError:
        db_drugs = set()

    for d in db_drugs:
        if d and d not in ALIASES:
            known_aliases.append((d, d))
    known_aliases.sort(key=lambda kv: len(kv[0]), reverse=True)

    found_canonicals: List[Tuple[str, str]] = []  # (surface_or_canonical, canonical)
    seen_canonicals: Set[str] = set()

    for alias, canonical in known_aliases:
        if not alias:
            continue
        matched = False
        if alias.isascii():
            if re.search(r"\b" + re.escape(alias) + r"\b", q_lower):
                matched = True
        else:
            if alias in q_lower:
                matched = True

        if matched and canonical not in seen_canonicals:
            seen_canonicals.add(canonical)
            found_canonicals.append((canonical.title(), canonical))

    # Also check MedicineDatabase if available in backend.modules.ocr.medicine_db
    if not found_canonicals:
        try:
            try:
                from modules.ocr.medicine_db import default_medicine_db
            except ImportError:
                from backend.modules.ocr.medicine_db import default_medicine_db
            for word in re.findall(r"[a-zA-Z]{4,}", q_clean):
                if word.lower() in _NON_MEDICINE_STOPWORDS:
                    continue
                res = default_medicine_db.search(word, threshold=0.88)
                if res and res.is_confident and res.medicine:
                    cand_norm = normalize_medicine_name(res.medicine.name)
                    if cand_norm and cand_norm not in seen_canonicals:
                        seen_canonicals.add(cand_norm)
                        found_canonicals.append((res.medicine.name, cand_norm))
        except Exception:
            pass

    if found_canonicals:
        # Prefer medicines NOT already in elder's active medication list (i.e. the newly queried medicine)
        new_meds = [(label, norm) for label, norm in found_canonicals if norm not in existing_norms]
        if len(new_meds) == 1:
            return new_meds[0][0], False, []
        if len(new_meds) > 1:
            return None, True, [label for label, _ in new_meds]

    # Check if user only used ambiguous category terms (e.g. "painkiller", "പ്രഷർ ഗുളിക")
    for amb in sorted(AMBIGUOUS_MEDICINE_TERMS, key=len, reverse=True):
        if amb in {"മരുന്ന്", "ഗുളിക", "new medicine", "new tablet", "other medicine", "ഈ മരുന്ന്"}:
            continue
        if amb.isascii():
            if re.search(r"\b" + re.escape(amb) + r"\b", q_lower):
                return None, True, [amb]
        elif amb in q_lower:
            return None, True, [amb]

    # Try extracting an unknown / misspelled medicine name using explicit linguistic patterns
    unknown_patterns = [
        # English patterns: "take <X> with", "start <X>", "about <X>", "is <X> safe", "<X> interact", "<X> tablet/medicine"
        r"\b(?:take|taking|start|starting|use|using|add|combine|mix|check|about|called|named)\s+([a-zA-Z][a-zA-Z0-9\-]{2,})(?:\s+\d+\s*(?:mg|mcg|g|ml))?",
        r"\bis\s+([a-zA-Z][a-zA-Z0-9\-]{2,})\s+safe\b",
        r"\b(?:with|along with)\s+([a-zA-Z][a-zA-Z0-9\-]{2,})(?:\s+\d+\s*(?:mg|mcg|g|ml))?",
        r"\b([a-zA-Z][a-zA-Z0-9\-]{2,})\s+(?:interact|interacts|interaction|tablet|tablets|medicine|capsule|pill|syrup)\b",
        # Malayalam patterns: "<X> എന്ന മരുന്ന്", "<X> മരുന്ന്", "<X> ഗുളിക", "<X> കൂടെ/ഒപ്പം/ഒരുമിച്ച്/കഴിക്കാമോ"
        r"([a-zA-Z\u0d00-\u0d7f][a-zA-Z0-9\u0d00-\u0d7f\-]{2,})\s+(?:എന്ന\s+)?(?:മരുന്ന്|മരുന്നും|ഗുളിക|ഗുളികയും|കൂടെ|ഒപ്പം|ഒരുമിച്ച്|ചേർത്ത്|കൂടി|കഴിക്കാമോ|കഴിച്ചാൽ)",
    ]
    for pat in unknown_patterns:
        for m in re.finditer(pat, q_clean, flags=re.IGNORECASE):
            token = m.group(1).strip()
            token_l = token.lower()
            if token_l in _NON_MEDICINE_STOPWORDS:
                continue
            if normalize_medicine_name(token) in existing_norms:
                continue
            if len(token) >= 3:
                return token, False, []

    # If all named medicines were already in existing_medicines and no unknown token was found,
    # fall back to the first recognized medicine in the query.
    if found_canonicals:
        return found_canonicals[0][0], False, []

    # Fallback to active OCR medicine context if user asked about "this medicine"
    if active_ocr_medicine and active_ocr_medicine.strip():
        return active_ocr_medicine.strip(), False, []

    return None, False, []


def evaluate_interaction_query(
    queried_medicine: Optional[str],
    existing_medicines: Optional[List[str]],
    meds_available: bool = True,
    is_ambiguous: bool = False,
    ambiguous_candidates: Optional[List[str]] = None,
    db_path: Optional[Path] = None,
) -> DDICheckResult:
    """
    Deterministic DDI evaluation entry point for the FastAPI conversational flow.
    Handles:
    - Ambiguous / unclear medicine names
    - Unknown or misspelled medicine names (without pretending safe)
    - Missing / unavailable elder medication records
    - Missing / corrupted DDI SQLite database
    - Zero, one, or multiple matching drug-drug interactions
    """
    if is_ambiguous:
        return DDICheckResult(
            status="ambiguous_medicine",
            queried_medicine=queried_medicine,
            current_medicines=list(existing_medicines or []),
            ambiguous_candidates=list(ambiguous_candidates or []),
        )

    if not queried_medicine or not str(queried_medicine).strip():
        return DDICheckResult(
            status="unclear_medicine",
            current_medicines=list(existing_medicines or []),
        )

    raw_med = str(queried_medicine).strip()
    norm_med = normalize_medicine_name(raw_med)
    if not norm_med or norm_med in AMBIGUOUS_MEDICINE_TERMS:
        return DDICheckResult(
            status="unclear_medicine",
            queried_medicine=raw_med,
            current_medicines=list(existing_medicines or []),
        )

    if not meds_available or existing_medicines is None:
        return DDICheckResult(
            status="meds_unavailable",
            queried_medicine=raw_med,
            normalized_medicine=norm_med,
            error="Elder current medication list is unavailable.",
        )

    clean_current = [str(m).strip() for m in existing_medicines if m and str(m).strip()]

    # Verify DDI DB availability and known drugs first
    try:
        db_drugs = get_known_ddi_drugs(db_path)
    except DDIDatabaseError as exc:
        return DDICheckResult(
            status="db_error",
            queried_medicine=raw_med,
            normalized_medicine=norm_med,
            current_medicines=clean_current,
            error=str(exc),
        )

    recognized_drugs = _get_all_recognized_medicines(db_drugs, clean_current)
    if norm_med not in recognized_drugs:
        suggestions = _find_fuzzy_suggestions(norm_med, recognized_drugs)
        return DDICheckResult(
            status="unknown_medicine",
            queried_medicine=raw_med,
            normalized_medicine=norm_med,
            current_medicines=clean_current,
            suggestions=suggestions,
        )

    if not clean_current:
        return DDICheckResult(
            status="no_current_meds",
            queried_medicine=raw_med,
            normalized_medicine=norm_med,
            current_medicines=[],
        )

    try:
        matches = check_interactions(raw_med, clean_current, db_path=db_path)
    except DDIDatabaseError as exc:
        return DDICheckResult(
            status="db_error",
            queried_medicine=raw_med,
            normalized_medicine=norm_med,
            current_medicines=clean_current,
            error=str(exc),
        )

    if matches:
        return DDICheckResult(
            status="interaction_found",
            queried_medicine=raw_med,
            normalized_medicine=norm_med,
            current_medicines=clean_current,
            interactions=matches,
        )

    return DDICheckResult(
        status="no_interaction",
        queried_medicine=raw_med,
        normalized_medicine=norm_med,
        current_medicines=clean_current,
        interactions=[],
    )


def is_current_medicines_pair_query(query_text: str) -> bool:
    """Returns True if the query asks about interactions among the elder's own current medicines."""
    q_lower = (query_text or "").lower()
    return any(
        kw in q_lower
        for kw in (
            "തമ്മിൽ",
            "between my medicines",
            "between my medications",
            "between these medicines",
            "each other",
            "among my medicines",
            "my current medicines",
            "കഴിക്കുന്ന മരുന്നുകൾ",
            "നിലവിലെ മരുന്നുകൾ",
        )
    )


def evaluate_current_medicines_interactions(
    existing_medicines: Optional[List[str]],
    meds_available: bool = True,
    db_path: Optional[Path] = None,
) -> DDICheckResult:
    """
    Checks pairwise drug-drug interactions across the elder's own active prescribed medicines.
    Reuses `check_interactions` and `get_known_ddi_drugs` without duplicating DB queries.
    """
    if not meds_available or existing_medicines is None:
        return DDICheckResult(
            status="meds_unavailable",
            queried_medicine="__CURRENT_MEDS__",
            error="Elder current medication list is unavailable.",
        )

    clean_current = [str(m).strip() for m in existing_medicines if m and str(m).strip()]
    try:
        get_known_ddi_drugs(db_path)
    except DDIDatabaseError as exc:
        return DDICheckResult(
            status="db_error",
            queried_medicine="__CURRENT_MEDS__",
            current_medicines=clean_current,
            error=str(exc),
        )

    if not clean_current:
        return DDICheckResult(
            status="no_current_meds",
            queried_medicine="__CURRENT_MEDS__",
            current_medicines=[],
        )

    all_matches: List[Dict[str, Any]] = []
    seen_pairs: Set[Tuple[str, str]] = set()
    try:
        for idx, med_a in enumerate(clean_current):
            others = clean_current[idx + 1 :]
            if not others:
                continue
            for m in check_interactions(med_a, others, db_path=db_path):
                pair = tuple(
                    sorted([
                        normalize_medicine_name(str(m.get("queried_medicine") or "")),
                        normalize_medicine_name(str(m.get("matched_current_medicine") or "")),
                    ])
                )
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                all_matches.append(m)
    except DDIDatabaseError as exc:
        return DDICheckResult(
            status="db_error",
            queried_medicine="__CURRENT_MEDS__",
            current_medicines=clean_current,
            error=str(exc),
        )

    all_matches.sort(key=lambda item: SEVERITY_ORDER.get((item.get("severity") or "").lower(), 99))

    return DDICheckResult(
        status="interaction_found" if all_matches else "no_interaction",
        queried_medicine="__CURRENT_MEDS__",
        current_medicines=clean_current,
        interactions=all_matches,
    )
