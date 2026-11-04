"""
Medicine Database Module.
Provides local structured medicine knowledge with fuzzy matching,
confidence scoring, and safe threshold validation.
"""

import difflib
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("ocr.medicine_db")


@dataclass
class MedicineRecord:
    id: str
    name: str
    generic_name: str
    brand_names: List[str]
    dosage_forms: List[str]
    common_strengths: List[str]
    manufacturer: Optional[str] = ""
    common_uses: Optional[str] = ""
    malayalam_summary: Optional[str] = ""
    instructions: Optional[str] = ""
    warnings: Optional[str] = ""


@dataclass
class MatchResult:
    medicine: Optional[MedicineRecord]
    match_confidence: float
    matched_by: str
    matched_term: str
    is_confident: bool


class MedicineDatabase:
    """In-memory and expandable local medicine knowledge repository."""

    CONFIDENCE_THRESHOLD = 0.7

    def __init__(self):
        self._database: Dict[str, MedicineRecord] = {}
        self._seed_default_medicines()

    def _seed_default_medicines(self):
        """Seeds common Kerala/Indian clinical medications."""
        seeds = [
            MedicineRecord(
                id="med_paracetamol",
                name="Paracetamol",
                generic_name="Paracetamol / Acetaminophen",
                brand_names=["Dolo 650", "Dolo", "Calpol", "Crocin", "Pacimol", "PCM"],
                dosage_forms=["Tablet", "Syrup", "Drops"],
                common_strengths=["500 mg", "650 mg", "250 mg/5ml", "120 mg/5ml"],
                manufacturer="Micro Labs / GSK",
                common_uses="Fever, mild to moderate body pain, headache",
                malayalam_summary="പനിക്കും ശരീരവേദനയ്ക്കും തലവേദനയ്ക്കും കഴിക്കുന്ന മരുന്നാണ് പാരസെറ്റമോൾ (Paracetamol / Dolo 650).",
                instructions="Take with water after food.",
                warnings="Do not exceed 4000 mg daily. Consult doctor if fever persists for more than 3 days.",
            ),
            MedicineRecord(
                id="med_pantoprazole",
                name="Pantoprazole",
                generic_name="Pantoprazole",
                brand_names=["Pantocid", "Pan 40", "Pantodac", "Pan"],
                dosage_forms=["Tablet", "Capsule", "Injection"],
                common_strengths=["20 mg", "40 mg"],
                manufacturer="Sun Pharma / Alkem",
                common_uses="Acidity, gastroesophageal reflux (GERD), stomach ulcer prevention",
                malayalam_summary="നെഞ്ചെരിച്ചിലിനും ഗ്യാസിനും അസിഡിറ്റിക്കും കൊടുക്കുന്ന മരുന്നാണ് പാൻടോപ്രാസോൾ (Pantoprazole).",
                instructions="Take empty stomach in the morning before food.",
                warnings="Swallow whole, do not crush or chew.",
            ),
            MedicineRecord(
                id="med_metformin",
                name="Metformin",
                generic_name="Metformin Hydrochloride",
                brand_names=["Glycomet", "Glucophage", "Obimet"],
                dosage_forms=["Tablet", "Extended Release Tablet"],
                common_strengths=["500 mg", "850 mg", "1000 mg", "SR 500 mg"],
                manufacturer="USV / Sanofi",
                common_uses="Type 2 Diabetes mellitus (blood sugar control)",
                malayalam_summary="പ്രമേഹം (ബ്ലഡ് ഷുഗർ) നിയന്ത്രിക്കാൻ ഉപയോഗിക്കുന്ന മരുന്നാണ് മെറ്റ്ഫോർമിൻ (Metformin / Glycomet).",
                instructions="Take with or immediately after meals to reduce stomach discomfort.",
                warnings="Do not skip meals while taking this medicine. Check kidney parameters periodically.",
            ),
            MedicineRecord(
                id="med_amlodipine",
                name="Amlodipine",
                generic_name="Amlodipine Besylate",
                brand_names=["Amlong", "Stamlo", "Norvasc", "Amlodac"],
                dosage_forms=["Tablet"],
                common_strengths=["2.5 mg", "5 mg", "10 mg"],
                manufacturer="Micro Labs / Dr. Reddy's",
                common_uses="Hypertension (high blood pressure), angina",
                malayalam_summary="രക്തസമ്മർദ്ദം (ബി.പി) നിയന്ത്രിക്കാൻ സഹായിക്കുന്ന മരുന്നാണ് ആംലോഡിപൈൻ (Amlodipine / Amlong).",
                instructions="Take once daily at the same time every day.",
                warnings="Watch for swelling in feet or ankles. Do not stop abruptly without doctor advice.",
            ),
            MedicineRecord(
                id="med_telmisartan",
                name="Telmisartan",
                generic_name="Telmisartan",
                brand_names=["Telma", "Telmikind", "Telvas", "Telsartan"],
                dosage_forms=["Tablet"],
                common_strengths=["20 mg", "40 mg", "80 mg"],
                manufacturer="Glenmark / Mankind",
                common_uses="High blood pressure, cardiovascular risk reduction",
                malayalam_summary="പ്രഷർ (രക്തസമ്മർദ്ദം) കുറയ്ക്കാൻ കഴിക്കുന്ന മരുന്നാണ് ടെൽമിസാർട്ടൻ (Telmisartan / Telma 40).",
                instructions="Take once daily, with or without food.",
                warnings="Regular BP monitoring is advised. Avoid excessive potassium supplements.",
            ),
            MedicineRecord(
                id="med_atorvastatin",
                name="Atorvastatin",
                generic_name="Atorvastatin Calcium",
                brand_names=["Atorva", "Lipitor", "Storvas", "Tonact"],
                dosage_forms=["Tablet"],
                common_strengths=["10 mg", "20 mg", "40 mg"],
                manufacturer="Zydus / Sun Pharma",
                common_uses="Cholesterol management, heart attack prevention",
                malayalam_summary="കൊളസ്ട്രോൾ കുറയ്ക്കാനും ഹൃദയാരോഗ്യം സംരക്ഷിക്കാനും നൽകുന്ന മരുന്നാണ് അറ്റോർവാസ്റ്റാറ്റിൻ (Atorvastatin).",
                instructions="Usually taken at night after dinner.",
                warnings="Report unexplained muscle pain or weakness to doctor immediately.",
            ),
            MedicineRecord(
                id="med_cetirizine",
                name="Cetirizine",
                generic_name="Cetirizine Hydrochloride",
                brand_names=["Cetzine", "Zyrtec", "Alerid", "Okacet"],
                dosage_forms=["Tablet", "Syrup"],
                common_strengths=["5 mg", "10 mg"],
                manufacturer="Dr. Reddy's / Cipla",
                common_uses="Allergies, runny nose, sneezing, itching, skin rashes",
                malayalam_summary="തുമ്മൽ, ജലദോഷം, അലർജി, ചൊറിച്ചിൽ എന്നിവ മാറ്റാൻ സഹായിക്കുന്ന മരുന്നാണ് സെറ്റിറിസിൻ (Cetirizine).",
                instructions="Preferably take at night, as it may cause slight drowsiness.",
                warnings="May cause drowsiness. Avoid driving or operating machinery after intake.",
            ),
            MedicineRecord(
                id="med_azithromycin",
                name="Azithromycin",
                generic_name="Azithromycin",
                brand_names=["Azithral", "Azee", "Zady", "Azax"],
                dosage_forms=["Tablet", "Capsule", "Suspension"],
                common_strengths=["250 mg", "500 mg"],
                manufacturer="Alembic / Cipla",
                common_uses="Bacterial infections of throat, chest, sinuses, and skin",
                malayalam_summary="തൊണ്ടവേദന, കഫക്കെട്ട്, ബാക്ടീരിയൽ അണുബാധകൾ എന്നിവയ്ക്കുള്ള ആന്റിബയോട്ടിക്കാണ് അസിത്രോമൈസിൻ (Azithromycin).",
                instructions="Take 1 hour before or 2 hours after food. Complete the full prescribed course.",
                warnings="Do not stop antibiotic course prematurely even if feeling better.",
            ),
            MedicineRecord(
                id="med_amoxicillin",
                name="Amoxicillin",
                generic_name="Amoxicillin + Potassium Clavulanate",
                brand_names=["Augmentin", "Moxikind-CV", "Clavam", "Novamox"],
                dosage_forms=["Tablet", "Syrup", "Capsule"],
                common_strengths=["375 mg", "500 mg", "625 mg"],
                manufacturer="GSK / Alkem",
                common_uses="Respiratory tract infections, dental infections, ear/nose infections",
                malayalam_summary="ഗുരുതരമായ അണുബാധകൾക്കും പഴുപ്പിനും നൽകുന്ന ആന്റിബയോട്ടിക്കാണ് ഓഗ്മെന്റിൻ / അമോക്സിസില്ലിൻ (Amoxicillin / Augmentin).",
                instructions="Take at the start of a meal to prevent stomach upset.",
                warnings="Inform doctor if allergic to penicillin.",
            ),
            MedicineRecord(
                id="med_losartan",
                name="Losartan",
                generic_name="Losartan Potassium",
                brand_names=["Losacar", "Repace", "Tozaar", "Cozaar"],
                dosage_forms=["Tablet"],
                common_strengths=["25 mg", "50 mg"],
                manufacturer="Sun Pharma / Torrent",
                common_uses="High blood pressure, kidney protection in diabetes",
                malayalam_summary="രക്തസമ്മർദ്ദം നിയന്ത്രിക്കുന്നതിനുള്ള മരുന്നാണ് ലൊസാർട്ടൻ (Losartan).",
                instructions="Take with water at the same time daily.",
                warnings="Regular BP checkups recommended.",
            ),
            MedicineRecord(
                id="med_diclofenac",
                name="Diclofenac",
                generic_name="Diclofenac Sodium / Potassium",
                brand_names=["Voveran", "Dynapar", "Volini"],
                dosage_forms=["Tablet", "Gel", "Injection"],
                common_strengths=["50 mg", "75 mg", "100 mg SR"],
                manufacturer="Novartis / Troikaa",
                common_uses="Severe pain, joint pain, arthritis, swelling",
                malayalam_summary="കഠിനമായ വേദനയ്ക്കും സന്ധിവേദനയ്ക്കും വീക്കത്തിനും നൽകുന്ന പെയിൻ കില്ലറാണ് വൊവെറാൻ / ഡിക്ലോഫെനാക് (Diclofenac / Voveran).",
                instructions="Always take strictly after food to protect stomach lining.",
                warnings="Avoid prolonged self-use if suffering from kidney disease, ulcers, or high BP.",
            ),
            MedicineRecord(
                id="med_warfarin",
                name="Warfarin",
                generic_name="Warfarin Sodium",
                brand_names=["Coumadin", "Warf"],
                dosage_forms=["Tablet"],
                common_strengths=["1 mg", "2 mg", "5 mg"],
                manufacturer="Cipla / Abbott",
                common_uses="Blood thinner, prevention of harmful blood clots, stroke prevention",
                malayalam_summary="രക്തം കട്ടപിടിക്കുന്നത് തടയാൻ കൊടുക്കുന്ന ബ്ലഡ് തിന്നർ മരുന്നാണ് വാർഫാരിൻ (Warfarin).",
                instructions="Take strictly as instructed by doctor at the exact same hour every day.",
                warnings="High bleeding risk. Never combine with painkillers like Ibuprofen or Aspirin without doctor advice. Regular INR tests required.",
            ),
            MedicineRecord(
                id="med_ibuprofen",
                name="Ibuprofen",
                generic_name="Ibuprofen",
                brand_names=["Brufen", "Advil", "Combiflam"],
                dosage_forms=["Tablet", "Syrup"],
                common_strengths=["200 mg", "400 mg"],
                manufacturer="Abbott / Sanofi",
                common_uses="Pain, inflammation, fever",
                malayalam_summary="വേദനയ്ക്കും വീക്കത്തിനും നൽകുന്ന പെയിൻ കില്ലറാണ് ഐബുപ്രോഫെൻ (Ibuprofen / Brufen).",
                instructions="Take with or after food.",
                warnings="May cause stomach ulcers or increase bleeding risk with blood thinners like Warfarin.",
            ),
        ]
        for r in seeds:
            self._database[r.id] = r

    def add_medicine(self, record: MedicineRecord):
        """Adds or updates a medicine record in the repository."""
        self._database[record.id] = record

    def search(self, query: str, threshold: Optional[float] = None) -> MatchResult:
        """
        Carefully searches the database using exact matching followed by fuzzy similarity.
        Never marks weak matches as confident.
        """
        if not query or not query.strip():
            return MatchResult(
                medicine=None,
                match_confidence=0.0,
                matched_by="none",
                matched_term="",
                is_confident=False,
            )

        q_clean = query.strip().lower()
        active_threshold = threshold if threshold is not None else self.CONFIDENCE_THRESHOLD

        best_med: Optional[MedicineRecord] = None
        best_score = 0.0
        best_term = ""
        best_type = "none"

        # 1. Exact Name Matching
        for med in self._database.values():
            if q_clean == med.name.lower():
                return MatchResult(
                    medicine=med,
                    match_confidence=1.0,
                    matched_by="exact_name",
                    matched_term=med.name,
                    is_confident=True,
                )
            if q_clean == med.generic_name.lower():
                return MatchResult(
                    medicine=med,
                    match_confidence=1.0,
                    matched_by="exact_generic",
                    matched_term=med.generic_name,
                    is_confident=True,
                )
            for b in med.brand_names:
                if q_clean == b.lower():
                    return MatchResult(
                        medicine=med,
                        match_confidence=1.0,
                        matched_by="exact_brand",
                        matched_term=b,
                        is_confident=True,
                    )

        # 2. Fuzzy and Substring Matching
        for med in self._database.values():
            # Check name
            score_name = difflib.SequenceMatcher(None, q_clean, med.name.lower()).ratio()
            if q_clean in med.name.lower() or med.name.lower() in q_clean:
                score_name = max(score_name, 0.85)

            # Word-level overlap
            for word in q_clean.split():
                if len(word) >= 3:
                    w_score = difflib.SequenceMatcher(None, word, med.name.lower()).ratio()
                    if w_score > score_name:
                        score_name = w_score

            if score_name > best_score:
                best_score = score_name
                best_med = med
                best_term = med.name
                best_type = "fuzzy_name"

            # Check generic
            score_gen = difflib.SequenceMatcher(None, q_clean, med.generic_name.lower()).ratio()
            if score_gen > best_score:
                best_score = score_gen
                best_med = med
                best_term = med.generic_name
                best_type = "fuzzy_generic"

            # Check brands
            for b in med.brand_names:
                b_clean = b.lower()
                b_score = difflib.SequenceMatcher(None, q_clean, b_clean).ratio()
                if q_clean in b_clean or b_clean in q_clean:
                    b_score = max(b_score, 0.88)
                for word in q_clean.split():
                    if len(word) >= 3:
                        wb_score = difflib.SequenceMatcher(None, word, b_clean).ratio()
                        if wb_score > b_score:
                            b_score = wb_score

                if b_score > best_score:
                    best_score = b_score
                    best_med = med
                    best_term = b
                    best_type = "fuzzy_brand"

        is_confident = (best_score >= active_threshold) and (best_med is not None)

        return MatchResult(
            medicine=best_med if is_confident or best_score >= 0.5 else None,
            match_confidence=round(best_score, 2),
            matched_by=best_type if best_med else "none",
            matched_term=best_term,
            is_confident=is_confident,
        )


default_medicine_db = MedicineDatabase()
