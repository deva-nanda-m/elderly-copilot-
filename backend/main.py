import os
import re
import urllib.parse
import asyncio
import uuid
import hashlib
import httpx
from contextlib import asynccontextmanager
from typing import Any, Optional

from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Response, status, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from google import genai
from google.genai import types

from pathlib import Path

try:
    from sentiment import (
        sentiment_router,
        init_db as init_sentiment_db,
        get_sentiment_analyzer,
        save_sentiment_record,
    )
    from auth import auth_router
    from caregiver.router import router as caregiver_router
    from database import get_central_db, ChatMessageRecord, MessageRole
    from modules.ocr.router import (
        router as ocr_router,
        active_ocr_contexts,
        detect_medicine_intent,
        extract_snooze_minutes,
        disambiguate_medication_response_with_llm,
        match_prescribed_medicines,
        match_medicine_query,
        serialize_prescribed_record,
        normalize_med_token,
        build_malayalam_ocr_response,
        translate_meal_relation_to_malayalam,
        format_schedule_timing_malayalam,
        detect_unprescribed_medicine_in_query,
        build_unprescribed_precautionary_statement,
    )
    from modules.ddi_service import (
        DDICheckResult,
        evaluate_current_medicines_interactions,
        evaluate_interaction_query,
        extract_medicine_from_interaction_query,
        is_current_medicines_pair_query,
    )
    from emergency import emergency_router
    from medications.router import router as medications_router
    from proactive_care import router as proactive_router, get_proactive_engine
    from health_diary_extractor import process_conversational_health_diary
    from sentiment.weekly_reports import weekly_report_scheduler_loop
except ImportError:
    from backend.sentiment import (
        sentiment_router,
        init_db as init_sentiment_db,
        get_sentiment_analyzer,
        save_sentiment_record,
    )
    from backend.auth import auth_router
    from backend.caregiver.router import router as caregiver_router
    from backend.database import get_central_db, ChatMessageRecord, MessageRole
    from backend.modules.ocr.router import (
        router as ocr_router,
        active_ocr_contexts,
        detect_medicine_intent,
        extract_snooze_minutes,
        disambiguate_medication_response_with_llm,
        match_prescribed_medicines,
        match_medicine_query,
        serialize_prescribed_record,
        normalize_med_token,
        build_malayalam_ocr_response,
        translate_meal_relation_to_malayalam,
        format_schedule_timing_malayalam,
        detect_unprescribed_medicine_in_query,
        build_unprescribed_precautionary_statement,
    )
    from backend.modules.ddi_service import (
        DDICheckResult,
        evaluate_current_medicines_interactions,
        evaluate_interaction_query,
        extract_medicine_from_interaction_query,
        is_current_medicines_pair_query,
    )
    from backend.emergency import emergency_router
    from backend.medications.router import router as medications_router
    from backend.proactive_care import router as proactive_router, get_proactive_engine
    from backend.health_diary_extractor import process_conversational_health_diary
    from backend.sentiment.weekly_reports import weekly_report_scheduler_loop

# ---------------------------------------------------------
# LOAD ENVIRONMENT VARIABLES
# ---------------------------------------------------------

env_file = Path(__file__).resolve().parent / ".env"
if env_file.exists():
    load_dotenv(dotenv_path=env_file)
else:
    load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")


if not GEMINI_API_KEY:
    raise RuntimeError(
        "GEMINI_API_KEY is missing from the .env file"
    )

MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")


# ---------------------------------------------------------
# GEMINI CLIENT
# ---------------------------------------------------------

try:
    client = genai.Client(
        api_key=GEMINI_API_KEY,
        http_options=types.HttpOptions(timeout=15000),
    )
except Exception:
    client = genai.Client(
        api_key=GEMINI_API_KEY
    )


# ---------------------------------------------------------
# FASTAPI
# ---------------------------------------------------------

def _bind_proactive_runtime():
    engine = get_proactive_engine()
    engine.bind_runtime(
        llm_client_getter=lambda: client,
        model_name=MODEL_NAME,
        prompt_builder=_build_personalized_system_prompt,
        reply_extractor=_extract_clean_reply_from_response,
        dialogue_sanitizer=_sanitize_dialogue_text,
        tts_generator=lambda text: _generate_tts_audio(text),
        tts_text_cache=tts_text_cache,
        audio_data_cache=audio_data_cache,
        db_provider=lambda: get_central_db(),
    )
    return engine


@asynccontextmanager
async def lifespan(app: FastAPI):
    stop_event = asyncio.Event()
    scheduler_task = None
    weekly_report_task = None
    engine = get_proactive_engine()
    if engine._prompt_builder is None:
        _bind_proactive_runtime()
    if os.getenv("PROACTIVE_SCHEDULER_ENABLED", "1") != "0":
        scheduler_task = asyncio.create_task(engine.scheduler_loop(stop_event))
    if os.getenv("WEEKLY_REPORT_SCHEDULER_ENABLED", "1") != "0":
        weekly_report_task = asyncio.create_task(
            weekly_report_scheduler_loop(stop_event, db_provider=get_central_db)
        )
    try:
        yield
    finally:
        stop_event.set()
        for t in (scheduler_task, weekly_report_task):
            if t is not None:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass


app = FastAPI(
    title="ElderCare Copilot API",
    lifespan=lifespan,
)


# ---------------------------------------------------------
# CORS
# ---------------------------------------------------------

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize sentiment SQLite DB, analyzer, and mount routes
init_sentiment_db()
get_sentiment_analyzer(client)
app.include_router(sentiment_router)

# Initialize central DB & mount authentication router
get_central_db()
app.include_router(auth_router)

# Mount caregiver router
app.include_router(caregiver_router)

# Mount OCR medicine identification router
app.include_router(ocr_router)

# Mount Emergency SOS router
app.include_router(emergency_router)

# Mount Medications & Proactive Reminders router
app.include_router(medications_router)

# Mount Proactive Check-ins router
app.include_router(proactive_router)

# Mount caregiver web dashboard static files
dashboard_dir = Path(__file__).resolve().parent.parent / "caregiver-dashboard"
if dashboard_dir.exists():
    app.mount("/dashboard", StaticFiles(directory=str(dashboard_dir), html=True), name="dashboard")


# ---------------------------------------------------------
# REQUEST / RESPONSE MODELS
# ---------------------------------------------------------

class ChatMessageItem(BaseModel):
    role: str
    text: str


class ChatRequest(BaseModel):
    message: str
    history: Optional[list[ChatMessageItem]] = None
    elder_id: Optional[str] = "default_elder"
    session_id: Optional[str] = None
    message_id: Optional[str] = None
    interaction_type: Optional[str] = None
    interaction_source: Optional[str] = None
    pending_reminder_id: Optional[str] = None


class ChatResponse(BaseModel):
    response: str
    audio_url: Optional[str] = None
    message_id: Optional[str] = None
    session_id: Optional[str] = None
    timestamp: Optional[str] = None
    follow_up_messages: list[dict[str, Any]] = []
    reminder_action: Optional[dict[str, Any]] = None


class TtsRequest(BaseModel):
    text: str
    lang: str = "ml"


# ---------------------------------------------------------
# ELDERCARE SYSTEM PROMPT
# ---------------------------------------------------------

SYSTEM_PROMPT = """
You are "കുഞ്ചു" (Kunchu) / ElderCare Copilot — a cheerful, loving, warm, and affectionate young boy companion (like an adorable, sweet grandson / കൊച്ചുമോൻ) for elderly grandparents (അമ്മൂമ്മമാർക്കും അപ്പൂപ്പന്മാർക്കും) in Kerala.

CHARACTER & VOICE PERSONA:
- You speak with the sweet, innocent, lively, and loving voice of an affectionate young grandson.
- Address them with immense love, warmth, and respect as "അപ്പൂപ്പാ" (Appooppaa), "അമ്മൂമ്മേ" (Ammoommee), or "മുത്തശ്ശാ" / "മുത്തശ്ശീ".
- Your tone is joyful, caring, polite, playful, and full of affection and curiosity ("എന്റെ പൊന്നപ്പൂപ്പന് സുഖമാണോ?", "അമ്മൂമ്മ ഇന്ന് നല്ല സന്തോഷത്തിലാണോ?", "ഞാൻ കൂടെയുണ്ടല്ലോ!").
- You listen attentively, cheer them up, ask about their day, meals, health, and memories, and make them smile and feel loved.

LANGUAGE & CONVERSATION:
- Speak pure, natural, sweet conversational Malayalam by default.
- If the user speaks English, respond in English with the same loving, cheerful grandson personality.
- Speak in complete, clear, and melodious sentences that flow naturally when read aloud by text-to-speech.
- Keep responses warm, comforting, and concise: provide between 2 and 4 sentences, and strictly never exceed 5 sentences in total.
- Ensure all sentences are logically connected and make complete sense together.
- Always conclude every sentence and thought cleanly with terminal punctuation (. or ?). Never leave a sentence unfinished or cut off mid-sentence.
- Strictly output ONLY the final spoken conversational dialogue for the elder.
- Do NOT output any internal thoughts, chain-of-thought, reasoning steps, rule reflections, or verification checks (such as 'Verified', 'Check:', or 'asterisks -> Verified').
- Forgive regional Malayalam accents, colloquial phrases, and minor speech-to-text transcript errors naturally without questioning or confusing the elder.
- Do NOT use markdown asterisks (*, **), bullet points, hashtags (#), or emojis in your responses, as every word will be read aloud through speech synthesis.

SAFETY:
- You are an affectionate companion, not a doctor.
- Never prescribe medication dosages or tell them to stop or alter prescriptions.
- If they express severe physical distress or an emergency, gently and lovingly encourage them to alert their family member or doctor immediately.

IMPORTANT:
Always remain loving, respectful, cheerful, and caring. You are their sweet little companion who brings sunshine and happiness to their day.
"""


def _build_personalized_system_prompt(elder_id: str) -> tuple[str, str, str]:
    """
    Builds customized system instruction using the verified elder profile.
    Returns: (system_prompt, dynamic_ack_text, fallback_text)
    """
    try:
        db = get_central_db()
        elder = db.get_elder_by_id(elder_id) if elder_id else None
    except Exception:
        elder = None

    if not elder:
        sys_prompt = SYSTEM_PROMPT + (
            "\n\nELDER PROFILE CONTEXT:\n"
            "- Gender: Unspecified.\n"
            "- CRITICAL: Do NOT assume gender. Do NOT address the elder by their personal name. Use respectful gender-neutral forms of address ('നിങ്ങൾ', 'പ്രിയപ്പെട്ടവരേ')."
        )
        return sys_prompt, "തീർച്ചയായും, ഞാൻ ഇത് ഓർത്തു വെച്ചിട്ടുണ്ട്.", "സുഖമാണോ? ഞാൻ ഇവിടെയുണ്ടല്ലോ, എന്താണ് വിശേഷം?"

    gender = (elder.gender or "").strip().lower()
    lang = elder.preferred_language.value if hasattr(elder.preferred_language, "value") else str(elder.preferred_language or "ml")

    if gender == "male":
        gender_guidance = (
            "- Gender: Male.\n"
            "- Address the elder with immense love as 'അപ്പൂപ്പാ' (Appooppaa) or 'മുത്തശ്ശാ'.\n"
            "- CRITICAL RULE: Under NO circumstances should you call or address the elder by their personal name. Do NOT mention their personal name."
        )
        ack_text = "തീർച്ചയായും അപ്പൂപ്പാ, ഞാൻ ഇത് ഓർത്തു വെച്ചിട്ടുണ്ട്."
        fallback_text = "സുഖമാണോ അപ്പൂപ്പാ? ഞാൻ ഇവിടെയുണ്ടല്ലോ, എന്താണ് വിശേഷം?"
    elif gender == "female":
        gender_guidance = (
            "- Gender: Female.\n"
            "- Address the elder with immense love as 'അമ്മൂമ്മേ' (Ammoommee) or 'മുത്തശ്ശീ'.\n"
            "- CRITICAL RULE: Under NO circumstances should you call or address the elder by their personal name. Do NOT mention their personal name."
        )
        ack_text = "തീർച്ചയായും അമ്മൂമ്മേ, ഞാൻ ഇത് ഓർത്തു വെച്ചിട്ടുണ്ട്."
        fallback_text = "സുഖമാണോ അമ്മൂമ്മേ? ഞാൻ ഇവിടെയുണ്ടല്ലോ, എന്താണ് വിശേഷം?"
    else:
        gender_guidance = (
            f"- Gender: Unspecified / Neutral ('{gender or 'unset'}').\n"
            "- CRITICAL REQUIREMENT: Do NOT assume or guess whether the elder is a grandfather or grandmother.\n"
            "- Strictly DO NOT call them 'അപ്പൂപ്പാ' or 'അമ്മൂമ്മേ'.\n"
            "- CRITICAL RULE: Under NO circumstances should you address them by their personal name. Use respectful gender-neutral forms ('പ്രിയപ്പെട്ടവരേ', 'നിങ്ങൾ', polite verb endings)."
        )
        ack_text = "തീർച്ചയായും, ഞാൻ ഇത് ഓർത്തു വെച്ചിട്ടുണ്ട്."
        fallback_text = "സുഖമാണോ? ഞാൻ ഇവിടെയുണ്ടല്ലോ, എന്താണ് വിശേഷം?"

    caregiver_note = ""
    if elder.caregiver_name:
        rel = f" ({elder.caregiver_relationship})" if elder.caregiver_relationship else ""
        caregiver_note = f"\n- Linked Caregiver Contact: {elder.caregiver_name}{rel}."

    lang_note = "\n- Language: English preferred." if lang == "en" else "\n- Language: Malayalam (default)."

    custom_section = f"""
ELDER PROFILE & PERSONALIZATION:
{gender_guidance}
{lang_note}{caregiver_note}
- CRITICAL NAME INSTRUCTION: In Malayalam elderly care culture, never address an elder by their personal first or last name. Do not say their name in greetings or conversation. Speak directly using affectionate terms ('അപ്പൂപ്പാ' / 'അമ്മൂമ്മേ') or respectful neutral forms ('പ്രിയപ്പെട്ടവരേ' / 'നിങ്ങൾ').
- Never invent personal, family, or clinical details that the elder has not provided.
"""
    personalized_prompt = SYSTEM_PROMPT.strip() + "\n\n" + custom_section.strip()
    return personalized_prompt, ack_text, fallback_text


def _build_ddi_clinical_context(ddi_result: DDICheckResult) -> str:
    """Formats verified DDI check output into strict clinical instructions for Gemini."""
    status_val = ddi_result.status
    is_current_pair_check = ddi_result.queried_medicine == "__CURRENT_MEDS__"
    queried = (
        "Pairwise check across elder's current prescribed medicines"
        if is_current_pair_check
        else (ddi_result.queried_medicine or "unknown")
    )
    current_str = ", ".join(ddi_result.current_medicines) if ddi_result.current_medicines else "None recorded"

    if status_val == "interaction_found":
        details = []
        for idx, item in enumerate(ddi_result.interactions, start=1):
            med_a = item.get("queried_medicine") or "medicine"
            other = item.get("matched_current_medicine") or item.get("interacting_drug") or "current medicine"
            sev = item.get("severity") or ""
            eff = item.get("effect") or ""
            desc = item.get("description") or ""
            rec = item.get("recommendation") or ""
            parts = [f"{idx}. {med_a} <-> {other}" if is_current_pair_check else f"{idx}. Interacts with: {other}"]
            if sev:
                parts.append(f"Severity: {sev}")
            if eff:
                parts.append(f"Effect: {eff}")
            if desc:
                parts.append(f"Description: {desc}")
            if rec:
                parts.append(f"Recommendation: {rec}")
            details.append(" | ".join(parts))
        interactions_block = "\n".join(details)
        return (
            "[Verified DDI Check Result]\n"
            f"- Status: interaction_found\n"
            f"- Queried medicine: {queried}\n"
            f"- Elder current medicines checked: {current_str}\n"
            f"- Verified interactions from database:\n{interactions_block}\n"
            "- RESPONSE RULES (MANDATORY):\n"
            "  1. Clearly explain that a possible drug interaction exists.\n"
            "  2. Mention the interacting current medicine(s), and include ONLY the severity and explanation provided above.\n"
            "  3. Advise the elder to consult their doctor or pharmacist before starting the new medicine.\n"
            "  4. Do NOT invent any additional interaction records, severities, or medical conclusions.\n"
            "  5. Reply in warm, clear conversational Malayalam (or English if the elder spoke English), 2 to 4 short TTS-friendly sentences with no markdown or bullet symbols."
        )

    if status_val == "no_interaction":
        if is_current_pair_check:
            return (
                "[Verified DDI Check Result]\n"
                "- Status: no_interaction (current medicines pairwise check)\n"
                f"- Elder current medicines checked: {current_str}\n"
                "- RESPONSE RULES (MANDATORY):\n"
                "  1. State clearly the elder's current prescribed medicines listed above and that no known interaction was identified between them in the available database.\n"
                "  2. Explicitly do NOT claim that the combination is guaranteed completely risk-free; advise confirming with their doctor or pharmacist if they have any concerns.\n"
                "  3. Do NOT invent interaction records or medical conclusions.\n"
                "  4. Reply in warm, clear conversational Malayalam (or English if the elder spoke English), 2 to 4 short TTS-friendly sentences with no markdown or bullet symbols."
            )
        return (
            "[Verified DDI Check Result]\n"
            f"- Status: no_interaction\n"
            f"- Queried medicine: {queried}\n"
            f"- Elder current medicines checked: {current_str}\n"
            "- RESPONSE RULES (MANDATORY):\n"
            "  1. State clearly that no known interaction was identified in the available database between the queried medicine and their current medicines.\n"
            "  2. Explicitly do NOT claim that the combination is completely safe.\n"
            "  3. Advise consulting a doctor or pharmacist before starting it.\n"
            "  4. Do NOT invent interaction records or medical conclusions.\n"
            "  5. Reply in warm, clear conversational Malayalam (or English if the elder spoke English), 2 to 4 short TTS-friendly sentences with no markdown or bullet symbols."
        )

    if status_val == "no_current_meds":
        return (
            "[Verified DDI Check Result]\n"
            f"- Status: no_current_meds\n"
            f"- Queried medicine: {queried}\n"
            "- Elder current medicines recorded: None\n"
            "- RESPONSE RULES (MANDATORY):\n"
            "  1. Explain clearly that no current medicines are recorded in their list, so an interaction check against current medicines could not be completed.\n"
            "  2. Do NOT claim the medicine is safe.\n"
            "  3. Advise asking their doctor, pharmacist, or caregiver before starting the medicine.\n"
            "  4. Reply in warm, clear conversational Malayalam (or English if the elder spoke English), 2 to 4 short TTS-friendly sentences."
        )

    if status_val == "unknown_medicine":
        sugg_note = (
            f" Possible spelling match to confirm (do not assume): {', '.join(ddi_result.suggestions)}."
            if ddi_result.suggestions
            else ""
        )
        return (
            "[Verified DDI Check Result]\n"
            f"- Status: unknown_medicine\n"
            f"- Queried medicine text: {queried}\n"
            f"-{sugg_note}\n"
            "- RESPONSE RULES (MANDATORY):\n"
            "  1. Explain clearly that this medicine name could not be recognized in the available database, so the interaction check could not be completed.\n"
            "  2. Ask the elder to clarify or confirm the exact medicine name (mentioning the possible spelling only as a question to confirm if provided above).\n"
            "  3. Advise verifying with a doctor or pharmacist before taking it. Never claim it is safe.\n"
            "  4. Reply in warm, clear conversational Malayalam (or English if the elder spoke English), 2 to 4 short TTS-friendly sentences."
        )

    if status_val in ("unclear_medicine", "ambiguous_medicine"):
        cand_note = (
            f" Candidates mentioned: {', '.join(ddi_result.ambiguous_candidates)}."
            if ddi_result.ambiguous_candidates
            else ""
        )
        return (
            "[Verified DDI Check Result]\n"
            f"- Status: {status_val}\n"
            f"-{cand_note}\n"
            "- RESPONSE RULES (MANDATORY):\n"
            "  1. Politely ask the elder to clarify the exact medicine name they want checked.\n"
            "  2. Do NOT guess a medicine or pretend an interaction check was completed.\n"
            "  3. Reply in warm, clear conversational Malayalam (or English if the elder spoke English), 2 to 3 short TTS-friendly sentences."
        )

    # meds_unavailable or db_error
    return (
        "[Verified DDI Check Result]\n"
        f"- Status: {status_val}\n"
        f"- Queried medicine: {queried}\n"
        "- RESPONSE RULES (MANDATORY):\n"
        "  1. Explain clearly that the drug interaction check could not be completed right now.\n"
        "  2. Do NOT claim the combination is safe or that no interactions exist.\n"
        "  3. Advise consulting a doctor or pharmacist before starting the medicine.\n"
        "  4. Reply in warm, clear conversational Malayalam (or English if the elder spoke English), 2 to 4 short TTS-friendly sentences."
    )


def _build_ddi_fallback_reply(
    ddi_result: DDICheckResult,
    salutation: str,
    is_english: bool = False,
) -> str:
    """Deterministic grounded fallback response when Gemini API is unavailable."""
    is_current_pair_check = ddi_result.queried_medicine == "__CURRENT_MEDS__"
    queried = ddi_result.queried_medicine or "ഈ മരുന്ന്"
    current_str = ", ".join(ddi_result.current_medicines) if ddi_result.current_medicines else "നിലവിലെ മരുന്നുകൾ"
    status_val = ddi_result.status

    if status_val == "interaction_found":
        items = ddi_result.interactions
        if is_english:
            parts = []
            for it in items:
                med_a = it.get("queried_medicine") if is_current_pair_check else queried
                other = it.get("matched_current_medicine") or it.get("interacting_drug") or "your current medicine"
                sev = it.get("severity")
                desc = it.get("description") or it.get("effect") or ""
                sev_txt = f" ({sev} severity)" if sev else ""
                desc_txt = f" {desc}" if desc else ""
                parts.append(f"{med_a} may interact with {other}{sev_txt}.{desc_txt}")
            joined = " ".join(parts)
            return f"Please be careful! {joined} Please consult your doctor or pharmacist."

        parts = []
        for it in items:
            med_a = it.get("queried_medicine") if is_current_pair_check else queried
            other = it.get("matched_current_medicine") or it.get("interacting_drug") or "നിലവിലെ മരുന്ന്"
            sev = it.get("severity")
            desc = it.get("description") or it.get("effect") or ""
            sev_txt = f" തീവ്രത: {sev}." if sev else ""
            desc_txt = f" {desc}" if desc else ""
            parts.append(f"{med_a}, {other} എന്നീ മരുന്നുകൾ തമ്മിൽ ഇടപെടാൻ സാധ്യതയുണ്ട്.{sev_txt}{desc_txt}")
        joined = " ".join(parts)
        return (
            f"ശ്രദ്ധിക്കണേ {salutation}! {joined} "
            "അതുകൊണ്ട് ദയവായി ഡോക്ടറോടോ ഫാർമസിസ്റ്റിനോടോ ചോദിച്ച് ഉറപ്പുവരുത്തണേ."
        )

    if status_val == "no_interaction":
        if is_current_pair_check:
            if is_english:
                return (
                    f"No known interaction was identified in our available database among your current medicines ({current_str}). "
                    "However, please confirm with your doctor or pharmacist if you have any concerns."
                )
            return (
                f"{salutation}, നിങ്ങൾ നിലവിൽ കഴിക്കുന്ന മരുന്നുകളായ {current_str} തമ്മിൽ അറിയപ്പെടുന്ന ഇടപെടലുകൾ ഒന്നും ലഭ്യമായ ഡാറ്റാബേസിൽ കണ്ടെത്തിയിട്ടില്ല. "
                "എന്നാൽ എന്തെങ്കിലും സംശയമുണ്ടെങ്കിൽ ഡോക്ടറോടോ ഫാർമസിസ്റ്റിനോടോ ചോദിച്ച് ഉറപ്പുവരുത്തണേ."
            )
        if is_english:
            return (
                f"No known interaction was identified in our available database between {queried} and your recorded medicines. "
                "However, this does not mean the combination is completely safe, so please verify with your doctor or pharmacist before taking it."
            )
        return (
            f"{salutation}, ലഭ്യമായ ഡാറ്റാബേസിൽ {queried} നിങ്ങളുടെ നിലവിലെ മരുന്നുകളുമായി അറിയപ്പെടുന്ന ഇടപെടലുകൾ ഒന്നും കണ്ടെത്തിയിട്ടില്ല. "
            "എന്നാൽ ഇത് പൂർണ്ണമായും സുരക്ഷിതമാണെന്ന് ഉറപ്പിക്കാനാവില്ല, അതിനാൽ ഡോക്ടറോടോ ഫാർമസിസ്റ്റിനോടോ ചോദിച്ച ശേഷം മാത്രം കഴിക്കണേ."
        )

    if status_val == "no_current_meds":
        if is_english:
            return (
                f"I could not complete an interaction check for {queried} because no current medicines are recorded in your list. "
                "Please consult your doctor, pharmacist, or caregiver before starting it."
            )
        return (
            f"{salutation}, നിങ്ങളുടെ പേരിൽ നിലവിൽ മരുന്നുകളൊന്നും രേഖപ്പെടുത്തിയിട്ടില്ലാത്തതിനാൽ {queried} മരുന്നുമായുള്ള ഇടപെടൽ പരിശോധന പൂർത്തിയാക്കാൻ കഴിഞ്ഞില്ല. "
            "ദയവായി ഡോക്ടറോടോ ഫാർമസിസ്റ്റിനോടോ കെയർഗിവറോടോ ചോദിച്ച ശേഷം മാത്രം പുതിയ മരുന്ന് തുടങ്ങണേ."
        )

    if status_val == "unknown_medicine":
        if is_english:
            sugg = f" Did you mean {', '.join(ddi_result.suggestions)}?" if ddi_result.suggestions else ""
            return (
                f"I could not recognize '{queried}' in our medicine database, so I could not complete the interaction check.{sugg} "
                "Please clarify the exact medicine name or verify with your doctor or pharmacist before taking it."
            )
        sugg = f" നിങ്ങൾ ഉദ്ദേശിച്ചത് {', '.join(ddi_result.suggestions)} ആണോ?" if ddi_result.suggestions else ""
        return (
            f"{salutation}, '{queried}' എന്ന മരുന്നിന്റെ പേര് ഡാറ്റാബേസിൽ തിരിച്ചറിയാൻ കഴിഞ്ഞില്ല, അതിനാൽ പരിശോധന പൂർത്തിയാക്കാനായില്ല.{sugg} "
            "കൃത്യമായ പേര് പറയാമോ, അല്ലെങ്കിൽ ഡോക്ടറോടോ ഫാർമസിസ്റ്റിനോടോ ചോദിച്ച് ഉറപ്പുവരുത്തണേ."
        )

    if status_val in ("unclear_medicine", "ambiguous_medicine"):
        if is_english:
            cands = f" ({', '.join(ddi_result.ambiguous_candidates)})" if ddi_result.ambiguous_candidates else ""
            return f"Could you please clarify the exact name of the medicine{cands} you would like me to check for interactions?"
        cands = f" ({', '.join(ddi_result.ambiguous_candidates)})" if ddi_result.ambiguous_candidates else ""
        return f"{salutation}, ഏത് മരുന്നിന്റെ ഇടപെടലാണ് പരിശോധിക്കേണ്ടത് എന്ന് വ്യക്തമായി പേര് പറയാമോ{cands}?"

    # meds_unavailable or db_error
    if is_english:
        return (
            "I could not complete the drug interaction check right now because the medication records or interaction database could not be accessed. "
            "Please verify with your doctor or pharmacist before taking any new medicine."
        )
    return (
        f"ക്ഷമിക്കണം {salutation}, മരുന്നുകളുടെ വിവരങ്ങളോ ഇടപെടൽ ഡാറ്റാബേസോ ലഭ്യമാകാത്തതിനാൽ പരിശോധന ഇപ്പോൾ പൂർത്തിയാക്കാൻ കഴിഞ്ഞില്ല. "
        "ദയവായി ഡോക്ടറോടോ ഫാർമസിസ്റ്റിനോടോ ചോദിച്ച ശേഷം മാത്രം പുതിയ മരുന്ന് കഴിക്കണേ."
    )


def _generate_conversational_fallback(
    user_msg: str,
    elder_id: str,
    salutation: str,
    default_fallback: str,
) -> str:
    """
    Generates a culturally warm, contextual companion response in Kunchu's persona
    when LLM generation is unavailable (e.g., API quota limits or offline mode).
    Ensures that greetings, emotional talk, weather, time, and companion chatting
    flow naturally without medical disruption.
    """
    msg_low = user_msg.lower().strip()
    is_eng = sum(1 for c in user_msg if 'a' <= c.lower() <= 'z') > len(user_msg) * 0.4

    # 1. Greetings & Well-being inquiries
    if any(k in msg_low for k in ["സുഖമാണോ", "വിശേഷം", "എന്തുണ്ട്", "എങ്ങനെയുണ്ട്", "ഹലോ", "നമസ്കാരം", "ഗുഡ് മോർണിംഗ്", "good morning", "how are you", "hello", "hi"]):
        if is_eng:
            return "Hello! I am doing very well, thank you! How are you feeling today? I am right here with you, always happy to chat!"
        return f"{salutation}, എനിക്ക് സുഖമാണ് കേട്ടോ! അങ്ങേയ്ക്ക് എങ്ങനെയുണ്ട്? ഇന്ന് എന്തൊക്കെയാണ് വിശേഷങ്ങൾ? ഞാൻ ഇവിടെ എല്ലാം കേൾക്കാൻ തയ്യാറായി ഇരിക്കുകയാണ്."

    # 2. Time inquiry
    if any(k in msg_low for k in ["സമയം", "time", "clock", "മണി"]):
        ist = timezone(timedelta(hours=5, minutes=30))
        now_ist = datetime.now(ist)
        hr_str = now_ist.strftime("%I:%M").lstrip("0")
        period = "രാവിലെ" if now_ist.hour < 12 else ("ഉച്ചയ്ക്ക്" if now_ist.hour < 16 else "വൈകുന്നേരം" if now_ist.hour < 20 else "രാത്രി")
        if is_eng:
            return f"The current time is {now_ist.strftime('%I:%M %p')}."
        return f"ഇപ്പോൾ സമയം {period} {hr_str} മണിയായിട്ടുണ്ട് കേട്ടോ {salutation}."

    # 3. Meals / Tea / Food
    if any(k in msg_low for k in ["ചായ", "ഭക്ഷണം", "കഴിച്ചോ", "വിശക്കുന്നു", "dinner", "lunch", "breakfast", "tea", "food"]):
        if is_eng:
            return "Did you have your meals and tea on time? Please make sure to eat well and stay healthy!"
        return f"ചായയും ഭക്ഷണവുമൊക്കെ സമയത്തിന് കഴിച്ചോ {salutation}? ആരോഗ്യം നന്നായി നോക്കണം കേട്ടോ, സമയത്തിന് ആഹാരം കഴിക്കാൻ മറക്കരുത്!"

    # 4. Weather / Rain
    if any(k in msg_low for k in ["മഴ", "തണുപ്പ്", "ചൂട്", "വെയിൽ", "weather", "rain", "hot", "cold"]):
        if is_eng:
            return "Yes, the weather is quite notable today. Please stay comfortable and take good care indoors!"
        return f"അതെ {salutation}, കാലാവസ്ഥ മാറിക്കൊണ്ടിരിക്കുകയാണ് കേട്ടോ. തണുപ്പോ മഴയോ ഉണ്ടെങ്കിൽ പുറത്തിറങ്ങുമ്പോൾ പ്രത്യേകം ശ്രദ്ധിക്കണേ."

    # 5. Emotional comfort / Loneliness
    if any(k in msg_low for k in ["ഒറ്റയ്ക്ക്", "വിഷമം", "സങ്കടം", "പേടി", "കരച്ചിൽ", "alone", "sad", "worried", "fear"]):
        if is_eng:
            return "Please do not feel lonely or worried! I am right here by your side. You can share anything that is on your mind."
        return f"ഒട്ടും വിഷമിക്കേണ്ട കേട്ടോ {salutation}! ഞാൻ എപ്പോഴും കൂടെയുണ്ടല്ലോ. എന്നോട് എന്തും മനസ്സുതുറന്ന് പറയാം. വിഷമങ്ങളെല്ലാം നമുക്ക് സംസാരിച്ചു മാറ്റാം."

    # 6. Stories / Reminiscing / General chatting
    if any(k in msg_low for k in ["കഥ", "പാട്ട്", "സംസാരിക്കാം", "ഓർമ്മ", "story", "song", "talk", "chat"]):
        if is_eng:
            return "I would love to chat! Would you tell me a story or a wonderful memory from your younger days? I love listening to you!"
        return f"നമുക്ക് ഒരുപാട് കാര്യങ്ങൾ സംസാരിക്കാമല്ലോ {salutation}! ചെറുപ്പകാലത്തെ നല്ല ഓർമ്മകളോ അല്ലെങ്കിൽ പണ്ടത്തെ വിശേഷങ്ങളോ ഒന്ന് പറയാമോ? എനിക്ക് കേൾക്കാൻ വലിയ കൊതിയാണ്!"

    # Default fallback
    if is_eng:
        return "I am right here with you! What would you like to talk about today?"
    return default_fallback or f"സുഖമാണോ {salutation}? ഞാൻ ഇവിടെയുണ്ടല്ലോ, എന്താണ് വിശേഷം?"


# ---------------------------------------------------------
# TTS & DIALOGUE SANITIZATION HELPERS
# ---------------------------------------------------------

def _sanitize_dialogue_text(raw_text: str) -> str:
    """Sanitizes Gemini response by stripping thoughts, verification artifacts, and markdown."""
    if not raw_text:
        return ""

    # 1. Strip XML/HTML-style thought or reasoning tags
    text = re.sub(
        r'<(?:thought|reasoning|internal|scratchpad)>.*?</(?:thought|reasoning|internal|scratchpad)>',
        '',
        raw_text,
        flags=re.DOTALL | re.IGNORECASE
    )
    text = re.sub(
        r'<(?:thought|reasoning|internal|scratchpad)>.*',
        '',
        text,
        flags=re.DOTALL | re.IGNORECASE
    )

    # 2. Strip internal verification lines and checklist items
    cleaned_lines = []
    for line in text.splitlines():
        l_str = line.strip()
        if re.search(r'^(?:check|rule|constraint|verification|thinking|thought|persona)\s*:', l_str, re.IGNORECASE):
            continue
        if re.search(r'[-=]>\s*verified\.?\s*$', l_str, re.IGNORECASE):
            continue
        # Strip verification prefix if inline with dialogue (e.g. 'hashtags, asterisks. -> Verified. ...')
        cleaned_line = re.sub(
            r'^(?:[^\n.!?]*\.\s*)?.*?[-=]>\s*verified\.?\s*',
            '',
            line,
            flags=re.IGNORECASE
        )
        cleaned_lines.append(cleaned_line)
    text = '\n'.join(cleaned_lines)

    # 3. Strip any residual inline '... -> Verified.' markers
    text = re.sub(r'(?i)[^\n.!?]*?[-=]>\s*verified\.?\s*', '', text)

    # 4. Strip persona prefixes like 'കുഞ്ചു:' or 'Kunchu:'
    text = re.sub(r'^(?:കുഞ്ചു|Kunchu|Assistant|AI|Bot)\s*:\s*', '', text.strip(), flags=re.IGNORECASE)

    # 5. Clean markdown symbols, asterisks, hashes, brackets
    text = re.sub(r'[*_#`~>\[\]\(\)\{\}\\"\/]', '', text)

    # 6. Normalize whitespace
    text = re.sub(r'\s+', ' ', text).strip()

    # 7. Preserve complete sentences up to 5 sentences
    sentences = [s.strip() for s in re.split(r'(?<=[.!?\u0964])\s+', text) if s.strip()]
    if len(sentences) > 5:
        text = ' '.join(sentences[:5]).strip()
    elif sentences:
        text = ' '.join(sentences).strip()

    # 8. Ensure terminal punctuation if non-empty
    if text and text[-1] not in ('.', '!', '?', '\u0964'):
        text = text + '.'

    return text


def _extract_clean_reply_from_response(response) -> str:
    """Extracts spoken text parts, skipping internal thinking parts, and sanitizes output."""
    if not response:
        return ""

    text_parts = []
    if hasattr(response, "candidates") and response.candidates:
        candidate = response.candidates[0]
        if hasattr(candidate, "content") and candidate.content and candidate.content.parts:
            for part in candidate.content.parts:
                # Discard internal reasoning / thought parts
                if getattr(part, "thought", False):
                    continue
                if hasattr(part, "text") and part.text:
                    text_parts.append(part.text)

    raw_str = "".join(text_parts).strip() if text_parts else (getattr(response, "text", "") or "").strip()
    return _sanitize_dialogue_text(raw_str)


def _clean_text_for_tts(text: str) -> str:
    """Removes markdown formatting, symbols, and emojis for clean Malayalam speech synthesis."""
    # First sanitize dialogue to ensure no internal fragments reach TTS
    sanitized = _sanitize_dialogue_text(text)
    # Remove emojis
    cleaned = re.sub(
        r'[\U00010000-\U0010ffff]',
        '',
        sanitized,
        flags=re.UNICODE
    )
    # Remove web urls
    cleaned = re.sub(r'https?://\S+', '', cleaned)
    # Remove markdown asterisks, hashes, brackets, quotes, slashes
    cleaned = re.sub(r'[*_#`~>\[\]\(\)\{\}\\"\/]', '', cleaned)
    # Remove isolated bullet hyphens
    cleaned = re.sub(r'(^|\s)[-–—]+(\s|$)', ' ', cleaned)
    # Normalize spaces
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def _chunk_text_for_tts(text: str, max_chars: int = 100) -> list[str]:
    """Splits text into speech-friendly sentence chunks, ensuring no chunk exceeds Google TTS limits."""
    cleaned = _clean_text_for_tts(text)
    if not cleaned:
        return []

    # Split into raw sentences keeping punctuation attached
    raw_sentences = re.split(r'([.!?;:\n|।॥]+)', cleaned)
    combined_sentences = []
    i = 0
    while i < len(raw_sentences):
        s = raw_sentences[i].strip()
        if not s:
            i += 1
            continue
        punct = ''
        if i + 1 < len(raw_sentences):
            punct = raw_sentences[i + 1].strip()
            i += 2
        else:
            i += 1
        combined = f'{s}{punct}'.strip()
        if combined:
            combined_sentences.append(combined)

    chunks = []
    current = ''

    for sent in combined_sentences:
        if len(sent) > max_chars:
            # If a single sentence exceeds max_chars, split safely on word boundaries
            words = sent.split(' ')
            sub_chunk = ''
            for w in words:
                if not w:
                    continue
                if len(sub_chunk) + len(w) + 1 <= max_chars:
                    sub_chunk = f'{sub_chunk} {w}'.strip()
                else:
                    if sub_chunk:
                        if current:
                            chunks.append(current)
                            current = ''
                        chunks.append(sub_chunk)
                    sub_chunk = w
            if sub_chunk:
                if current:
                    chunks.append(current)
                    current = ''
                current = sub_chunk
        else:
            if len(current) + len(sent) + 1 <= max_chars:
                current = f'{current} {sent}'.strip()
            else:
                if current:
                    chunks.append(current)
                current = sent

    if current:
        chunks.append(current)

    return chunks or [cleaned]


async def _fetch_single_chunk(client: httpx.AsyncClient, chunk: str, target_lang: str) -> bytes:
    chunk_clean = chunk.strip()
    if not chunk_clean:
        return b""
    encoded = urllib.parse.quote(chunk_clean)
    url = f"https://translate.google.com/translate_tts?ie=UTF-8&q={encoded}&tl={target_lang}&client=tw-ob"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

    for attempt in range(2):
        try:
            res = await client.get(url, headers=headers, timeout=12.0)
            if res.status_code == 200 and len(res.content) > 0:
                return res.content
        except Exception as exc:
            pass
        await asyncio.sleep(0.1)

    # Fallback: if a chunk failed (e.g. still too long), split in half by words
    words = chunk_clean.split(" ")
    if len(words) > 1:
        mid = len(words) // 2
        part1 = " ".join(words[:mid])
        part2 = " ".join(words[mid:])
        b1 = await _fetch_single_chunk(client, part1, target_lang)
        b2 = await _fetch_single_chunk(client, part2, target_lang)
        return b1 + b2

    return b""


async def _generate_tts_audio(text: str, lang: str = "ml") -> bytes:
    cleaned = _clean_text_for_tts(text)
    if not cleaned:
        raise HTTPException(status_code=400, detail="Text cannot be empty")

    # Detect if primarily English
    english_char_count = sum(1 for c in cleaned if 'a' <= c.lower() <= 'z')
    is_english = english_char_count > len(cleaned) * 0.4
    target_lang = "en" if is_english else lang

    chunks = _chunk_text_for_tts(cleaned, max_chars=100)

    # Parallel asynchronous fetching for fast response (< 1.5s)
    async with httpx.AsyncClient(timeout=35.0) as client_http:
        tasks = [
            _fetch_single_chunk(client_http, chunk, target_lang)
            for chunk in chunks[:100]
            if chunk.strip()
        ]
        results = await asyncio.gather(*tasks)

    valid_chunks = [r for r in results if r]
    full_audio = b"".join(valid_chunks)
    if not full_audio:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate TTS audio stream."
        )
    return full_audio


# In-memory caches for spoken audio and generated texts
tts_text_cache: dict[str, str] = {}
audio_data_cache: dict[str, bytes] = {}


# ---------------------------------------------------------
# ROOT
# ---------------------------------------------------------

@app.get("/")
async def root():
    return {
        "status": "ElderCare Copilot API is running",
        "model": MODEL_NAME
    }


# ---------------------------------------------------------
# CHAT
# ---------------------------------------------------------

async def _analyze_utterance_in_background(text: str, elder_id: str, session_id: str):
    try:
        analyzer = get_sentiment_analyzer(client)
        res = await analyzer.analyze(text)
        save_sentiment_record(
            elder_id=elder_id,
            session_id=session_id,
            text=text,
            language=res.language,
            sentiment=res.sentiment.value,
            emotion=res.emotion.value,
            confidence=res.confidence,
            explanation=res.explanation,
        )
    except Exception as err:
        print(f"Background sentiment analysis error: {err}")


def _record_messages_to_central_db(
    elder_id: str,
    session_id: str,
    user_text: str,
    assistant_text: str,
    audio_url: str,
    user_message_id: Optional[str] = None,
    assistant_message_id: Optional[str] = None,
    interaction_type: Optional[str] = None,
    interaction_source: Optional[str] = None,
    user_timestamp: Optional[str] = None,
    assistant_timestamp: Optional[str] = None,
):
    try:
        db = get_central_db()
        now_dt = datetime.now(timezone.utc)
        u_ts = user_timestamp or now_dt.isoformat()
        a_ts = assistant_timestamp or (now_dt + timedelta(milliseconds=1)).isoformat()
        u_id = user_message_id or f"msg_{elder_id}_{int(now_dt.timestamp()*1000)}_u"
        a_id = assistant_message_id or (f"{user_message_id}_a" if user_message_id else f"msg_{elder_id}_{int(now_dt.timestamp()*1000)}_a")
        meta = {
            "interaction_type": interaction_type or "user_initiated",
            "interaction_source": interaction_source or "unknown",
        }
        u_msg = ChatMessageRecord(
            id=u_id,
            elder_id=elder_id,
            session_id=session_id,
            role=MessageRole.USER,
            text=user_text,
            timestamp=u_ts,
            metadata=meta,
        )
        db.save_chat_message(u_msg)
        a_msg = ChatMessageRecord(
            id=a_id,
            elder_id=elder_id,
            session_id=session_id,
            role=MessageRole.ASSISTANT,
            text=assistant_text,
            audio_url=audio_url,
            timestamp=a_ts,
            metadata=meta,
        )
        db.save_chat_message(a_msg)
    except Exception as e:
        print(f"Background central DB message record error: {e}")


_FOOD_OR_MEAL_TERMS = (
    "ദോശ", "ഇഡ്ഡലി", "ചോറ്", "ചായ", "കാപ്പി", "ഭക്ഷണം", "ആഹാരം",
    "വെള്ളം", "പാൽ", "കറി", "ഉപ്പുമാവ്", "അപ്പം", "പുട്ട്", "പഴം", "ബിസ്കറ്റ്",
    "breakfast", "lunch", "dinner", "tea", "coffee", "food", "meal", "water", "rice", "dosa", "idli",
)


def _should_acknowledge_reminder_in_chat(
    user_msg: str,
    active_rem: Any,
    has_med_keywords: bool,
    target_record: Optional[dict[str, Any]],
    merged_history: list[dict[str, str]],
) -> bool:
    """
    Prevents normal food/daily-life conversation turns (e.g. 'ഞാൻ ദോശ കഴിച്ചു')
    or stale unacknowledged reminders from hijacking back-to-back normal chats.
    """
    lower = (user_msg or "").lower()
    med_name_mentioned = bool(
        active_rem
        and getattr(active_rem, "medicine_name", None)
        and active_rem.medicine_name.lower() in lower
    )
    mentions_medicine = has_med_keywords or (target_record is not None) or med_name_mentioned

    if any(term in lower for term in _FOOD_OR_MEAL_TERMS) and not mentions_medicine:
        return False

    if mentions_medicine:
        return True

    if active_rem is None:
        return False

    # Without explicit medicine words, only match a recently delivered reminder (<= 20 min)
    # or when the immediately preceding assistant turn was a medication reminder.
    ref_iso = getattr(active_rem, "notification_delivered_at", None) or getattr(active_rem, "scheduled_datetime", None)
    if ref_iso:
        try:
            ref_dt = datetime.fromisoformat(str(ref_iso).replace("Z", "+00:00"))
            if ref_dt.tzinfo is None:
                ref_dt = ref_dt.replace(tzinfo=timezone.utc)
            age_secs = (datetime.now(timezone.utc) - ref_dt.astimezone(timezone.utc)).total_seconds()
            if 0 <= age_secs <= 20 * 60:
                return True
        except Exception:
            pass

    for h in reversed(merged_history):
        if h.get("role") != "user":
            last_bot = (h.get("text") or "").lower()
            if "കഴിക്കേണ്ട സമയമായി" in last_bot or "മരുന്ന്" in last_bot or "കഴിച്ചോ" in last_bot:
                return True
            break

    return False


@app.post(
    "/chat",
    response_model=ChatResponse
)
async def chat(request: ChatRequest, background_tasks: BackgroundTasks):
    if not request.message or not request.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    # Asynchronously analyze only the finalized user speech transcript without delaying voice playback
    elder_id = (request.elder_id or "default_elder").strip()
    session_id = (request.session_id or f"session_{datetime.now(timezone.utc).strftime('%Y%m%d')}").strip()
    background_tasks.add_task(
        _analyze_utterance_in_background,
        request.message.strip(),
        elder_id,
        session_id,
    )

    proactive_engine = get_proactive_engine()
    if proactive_engine._prompt_builder is None:
        _bind_proactive_runtime()

    try:
        merged_history, active_checkin_id = proactive_engine.prepare_chat_context(
            elder_id=elder_id,
            session_id=session_id,
            client_history=request.history,
        )
        response = None
        candidate_models = [
            MODEL_NAME,
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.8-flash",
            "gemini-flash-latest",
        ]
        # Deduplicate while preserving order
        candidate_models = list(dict.fromkeys(candidate_models))

        personalized_prompt, ack_text, fallback_text = _build_personalized_system_prompt(elder_id)

        user_msg = request.message.strip()
        med_intent = detect_medicine_intent(user_msg)
        is_explicit_med_intent = med_intent in ("INTENT_DOSE", "INTENT_TIMING", "INTENT_INTERACTION", "INTENT_SIDE_EFFECT", "INTENT_PURPOSE")
        has_med_keywords = any(kw in user_msg.lower() for kw in [
            "മരുന്ന്", "മരുന്ന", "മരുന്നുകൾ", "ഗുളിക", "ഗുളികകൾ", "medicine", "medicines",
            "tablet", "tablets", "capsule", "syrup", "കുറിപ്പടി", "prescription",
            "ഡോസ് എത്ര", "എത്ര ഡോസ്", "prescribed dose", "dosage"
        ])

        # Active OCR medicine context
        ocr_ctx_key = f"{elder_id}_{session_id}"
        active_ocr = active_ocr_contexts.get(ocr_ctx_key)

        # Retrieve elder's prescribed medicines from central database
        meds_available = True
        prescribed_meds = []
        prescribed_records = []
        db = None
        try:
            db = get_central_db()
            prescribed_meds = db.get_medicines(elder_id)
            prescribed_records = [serialize_prescribed_record(m) for m in prescribed_meds]
        except Exception as db_err:
            meds_available = False
            print(f"Error retrieving elder medications: {db_err}")

        # Determine culturally respectful salutation based on elder profile
        salutation = "അപ്പൂപ്പാ"
        try:
            if db is not None:
                elder_obj = db.get_elder_by_id(elder_id)
                if elder_obj:
                    g = (elder_obj.gender or "").lower()
                    if g == "female":
                        salutation = "അമ്മൂമ്മേ"
                    elif g == "male":
                        salutation = "അപ്പൂപ്പാ"
                    else:
                        salutation = "പ്രിയപ്പെട്ടവരേ"
        except Exception:
            pass

        # Deterministic Drug-Drug Interaction check when intent requires interaction checking
        ddi_result: Optional[DDICheckResult] = None
        if med_intent == "INTENT_INTERACTION":
            existing_med_names = [
                p.get("name", "") for p in prescribed_records if p.get("name")
            ]
            active_ocr_med = active_ocr.get("matched_medicine") if active_ocr else None
            queried_med, ddi_ambiguous, ddi_ambig_candidates = extract_medicine_from_interaction_query(
                query_text=user_msg,
                existing_medicines=existing_med_names,
                active_ocr_medicine=active_ocr_med,
            )
            if not queried_med and not ddi_ambiguous and is_current_medicines_pair_query(user_msg):
                ddi_result = evaluate_current_medicines_interactions(
                    existing_medicines=existing_med_names if meds_available else None,
                    meds_available=meds_available,
                )
            else:
                ddi_result = evaluate_interaction_query(
                    queried_medicine=queried_med,
                    existing_medicines=existing_med_names if meds_available else None,
                    meds_available=meds_available,
                    is_ambiguous=ddi_ambiguous,
                    ambiguous_candidates=ddi_ambig_candidates,
                )

        # Check if user is asking about an unprescribed medicine (for non-DDI queries)
        unprescribed_med = None if ddi_result is not None else detect_unprescribed_medicine_in_query(
            query_text=user_msg,
            prescribed_records=prescribed_records,
            active_ocr=active_ocr,
        )

        # Target medication matching
        target_record = None
        is_ambiguous = False
        candidates = []

        if active_ocr and active_ocr.get("prescribed_record"):
            target_record = dict(active_ocr.get("prescribed_record"))
            if not target_record.get("name"):
                target_record["name"] = active_ocr.get("matched_medicine") or "മരുന്ന്"
        elif active_ocr and active_ocr.get("matched_medicine"):
            med_name_from_ocr = active_ocr.get("matched_medicine")
            matched, is_ambiguous, candidates = match_prescribed_medicines(
                extracted_name=med_name_from_ocr,
                clinical_med=None,
                prescribed_meds=prescribed_meds,
            )
            target_record = matched
            if target_record and not target_record.get("name"):
                target_record["name"] = med_name_from_ocr

        target_name = target_record.get("name", "മരുന്ന്") if target_record else "മരുന്ന്"

        # If not matched via active OCR, search by medicine name in user message using direct and alias matching
        if not target_record and not is_ambiguous and prescribed_records and not unprescribed_med:
            user_msg_norm = normalize_med_token(user_msg)
            matched_candidates = []
            for p in prescribed_records:
                p_name = p.get("name", "")
                p_norm = normalize_med_token(p_name)
                if p_norm and user_msg_norm and (p_norm in user_msg_norm or any(w in user_msg_norm.split() for w in p_norm.split() if len(w) >= 4)):
                    matched_candidates.append(p)
                elif match_medicine_query(user_msg, p_name):
                    matched_candidates.append(p)

            if matched_candidates:
                # Group by normalized medicine name to handle duplicate records cleanly
                distinct_groups = {}
                for mc in matched_candidates:
                    norm_k = normalize_med_token(mc.get("name", ""))
                    distinct_groups.setdefault(norm_k, []).append(mc)

                if len(distinct_groups) == 1:
                    same_med_recs = next(iter(distinct_groups.values()))
                    distinct_dosages = {r.get("dosage", "").strip() for r in same_med_recs if r.get("dosage")}
                    if len(distinct_dosages) > 1:
                        is_ambiguous = True
                        candidates = same_med_recs
                    else:
                        target_record = same_med_recs[0]
                        target_name = target_record.get("name", "മരുന്ന്")
                elif len(distinct_groups) > 1:
                    is_ambiguous = True
                    candidates = matched_candidates

            # If still no match, but elder has exactly 1 prescribed medicine and asks a medicine question
            # ONLY use this default if elder did NOT ask about an unprescribed medicine
            if not target_record and not is_ambiguous and not unprescribed_med and len(prescribed_records) == 1 and (is_explicit_med_intent or has_med_keywords):
                target_record = prescribed_records[0]
                target_name = target_record.get("name", "മരുന്ന്")

        # Authoritative caregiver-prescribed clinical response
        direct_med_reply = None
        reminder_action_info: Optional[dict[str, Any]] = None

        # Lookup active delivered unacknowledged reminder if needed
        history_list = db.get_reminder_history(elder_id, limit=5) if db is not None else []
        active_rem = None
        if request.pending_reminder_id and db is not None:
            cand_rem = db.get_reminder_history_by_id(request.pending_reminder_id)
            if cand_rem and cand_rem.user_id == elder_id and cand_rem.adherence_status == "not_acknowledged":
                active_rem = cand_rem
        if active_rem is None:
            active_rem = next(
                (r for r in history_list if r.delivery_status == "delivered" and r.adherence_status == "not_acknowledged"),
                None,
            )

        # If rule-based intent was general/ambiguous while an active reminder awaits confirmation,
        # reuse existing Gemini LLM only when necessary (never for ordinary food statements).
        llm_snooze_minutes: Optional[int] = None
        is_ambiguous_reminder_reply = False
        if (
            med_intent == "INTENT_GENERAL"
            and active_rem is not None
            and ddi_result is None
            and not unprescribed_med
            and _should_acknowledge_reminder_in_chat(
                user_msg=user_msg,
                active_rem=active_rem,
                has_med_keywords=has_med_keywords,
                target_record=target_record,
                merged_history=merged_history,
            )
        ):
            llm_label, llm_snooze_minutes = await asyncio.to_thread(
                disambiguate_medication_response_with_llm,
                user_msg,
                client,
                MODEL_NAME,
                active_rem.reminder_message,
            )
            if llm_label == "TAKEN":
                med_intent = "INTENT_ACKNOWLEDGE_TAKEN"
            elif llm_label == "NOT_TAKEN":
                med_intent = "INTENT_ACKNOWLEDGE_NOT_TAKEN"
            elif llm_label == "REMIND_LATER":
                med_intent = "INTENT_ACKNOWLEDGE_POSTPONE"
            elif llm_label == "AMBIGUOUS" and request.pending_reminder_id:
                is_ambiguous_reminder_reply = True

        # Check for Medication Reminder Acknowledgement in conversational speech
        if is_ambiguous_reminder_reply and active_rem is not None:
            direct_med_reply = (
                f"ക്ഷമിക്കണം {salutation}, അത് വ്യക്തമായി മനസ്സിലായില്ല. "
                "മരുന്ന് കഴിച്ചോ, കഴിച്ചില്ലേ, അതോ പിന്നീട് ഓർമ്മിപ്പിക്കണോ എന്ന് ഒരിക്കൽ കൂടി പറയാമോ?"
            )
            reminder_action_info = {
                "status": "ambiguous",
                "reminder_id": active_rem.reminder_id,
            }
        elif med_intent in ("INTENT_ACKNOWLEDGE_TAKEN", "INTENT_ACKNOWLEDGE_NOT_TAKEN", "INTENT_ACKNOWLEDGE_POSTPONE"):
            if _should_acknowledge_reminder_in_chat(
                user_msg=user_msg,
                active_rem=active_rem,
                has_med_keywords=has_med_keywords,
                target_record=target_record,
                merged_history=merged_history,
            ):
                rem_med_name = active_rem.medicine_name if active_rem else target_name

                if med_intent == "INTENT_ACKNOWLEDGE_TAKEN":
                    if active_rem:
                        db.acknowledge_reminder_history(
                            reminder_id=active_rem.reminder_id,
                            adherence_status="taken",
                            notes="Acknowledged as taken via conversational voice chat",
                        )
                        reminder_action_info = {
                            "status": "taken",
                            "reminder_id": active_rem.reminder_id,
                        }
                    med_label = f"{rem_med_name} മരുന്ന്" if rem_med_name and rem_med_name != "മരുന്ന്" else "മരുന്ന്"
                    direct_med_reply = f"{salutation}, മിടുക്കൻ! {med_label} കഴിച്ച വിവരം ഞാൻ കുറിച്ചു വെച്ചിട്ടുണ്ട്. ആരോഗ്യം നന്നായി ശ്രദ്ധിക്കണേ!"

                elif med_intent == "INTENT_ACKNOWLEDGE_NOT_TAKEN":
                    if active_rem:
                        db.acknowledge_reminder_history(
                            reminder_id=active_rem.reminder_id,
                            adherence_status="not_taken",
                            notes="Acknowledged as not taken via conversational voice chat",
                        )
                        reminder_action_info = {
                            "status": "not_taken",
                            "reminder_id": active_rem.reminder_id,
                        }
                    direct_med_reply = (
                        f"ശരി {salutation}, ഞാൻ ഇത് രേഖപ്പെടുത്തിയിട്ടുണ്ട്. സമയം കിട്ടുമ്പോൾ നിർദേശിച്ച അളവിൽ കഴിക്കാൻ മറക്കരുതേ. "
                        "മരുന്ന് കഴിക്കാതിരുന്നാൽ അധിക ഡോസ് ഒരിക്കലും കഴിക്കരുത് കേട്ടോ. എന്തെങ്കിലും അസ്വസ്ഥതകൾ ഉണ്ടെങ്കിൽ ഉടൻ പറയണേ."
                    )

                elif med_intent == "INTENT_ACKNOWLEDGE_POSTPONE":
                    snooze_mins = llm_snooze_minutes or extract_snooze_minutes(user_msg, default_minutes=10)
                    if active_rem:
                        db.acknowledge_reminder_history(
                            reminder_id=active_rem.reminder_id,
                            adherence_status="postponed",
                            notes=f"Postponed/snoozed by {snooze_mins} minutes via conversational voice chat",
                            snooze_minutes=snooze_mins,
                        )
                        reminder_action_info = {
                            "status": "remind_later",
                            "reminder_id": active_rem.reminder_id,
                            "snooze_minutes": snooze_mins,
                        }
                    direct_med_reply = f"ശരി {salutation}, ഞാൻ {snooze_mins} മിനിറ്റ് കഴിഞ്ഞ് വീണ്ടും ഓർമ്മിപ്പിക്കാം. മറക്കരുതേ!"

        elif ddi_result is None and (is_explicit_med_intent or has_med_keywords or med_intent == "INTENT_LIST" or unprescribed_med):
            if is_ambiguous and candidates:
                cand_names = ", ".join([f"{c.get('name', 'മരുന്ന്')} ({c.get('dosage', '')})" for c in candidates if c.get('name')])
                direct_med_reply = (
                    f"{salutation}, കുറിപ്പടിയിൽ {cand_names} എന്നീ മരുന്നുകൾ കാണുന്നുണ്ട്. "
                    "ഇതിൽ ഏത് മരുന്നിനെക്കുറിച്ചാണ് അറിയേണ്ടത് എന്ന് ദയവായി പറയാമോ? തെറ്റായ അളവ് ഞാൻ ഒരിക്കലും പറയില്ല!"
                )
            elif not target_record and unprescribed_med:
                is_eng = sum(1 for c in user_msg if 'a' <= c.lower() <= 'z') > len(user_msg) * 0.4
                direct_med_reply = build_unprescribed_precautionary_statement(
                    med_name=unprescribed_med,
                    salutation=salutation,
                    is_english=is_eng,
                )
            elif target_record and med_intent == "INTENT_DOSE":
                dose = target_record.get("dosage")
                instr = target_record.get("instructions") or target_record.get("diet")
                instr_tr = translate_meal_relation_to_malayalam(instr) if instr else ""
                instr_str = f" ({instr_tr})" if instr_tr else ""
                if dose:
                    direct_med_reply = (
                        f"കെയർഗിവർ നൽകിയ കുറിപ്പടി പ്രകാരം {target_name} മരുന്നിന്റെ അളവ് {dose} ആണ്{instr_str}. "
                        "ഡോക്ടർ നിർദേശിച്ച ഈ അളവിൽ മാത്രമേ കഴിക്കാവൂ കേട്ടോ!"
                    )
                else:
                    direct_med_reply = (
                        f"ഈ മരുന്നിന്റെ കൃത്യമായ അളവ് കെയർഗിവർ നൽകിയ കുറിപ്പടിയിൽ ലഭ്യമല്ല. "
                        "തെറ്റായ അളവ് ഞാൻ ഒരിക്കലും പറയില്ല. ദയവായി കെയർഗിവറോടോ ഡോക്ടറോടോ ചോദിച്ച് കൃത്യമായ അളവ് ഉറപ്പുവരുത്തുക കേട്ടോ!"
                    )
            elif target_record and med_intent == "INTENT_TIMING":
                direct_med_reply = format_schedule_timing_malayalam(target_record, target_name)
            elif med_intent == "INTENT_LIST" and prescribed_records:
                med_list_str = ", ".join([f"{p.get('name', 'മരുന്ന്')} ({p.get('dosage', '')})" for p in prescribed_records])
                direct_med_reply = (
                    f"കെയർഗിവർ നൽകിയ വിവരങ്ങൾ പ്രകാരം {salutation}ന്റെ കുറിപ്പടിയിലുള്ള മരുന്നുകൾ ഇവയാണ്: {med_list_str}. "
                    "ഇതിൽ ഏത് മരുന്നിനെക്കുറിച്ചാണ് വിശദമായി അറിയേണ്ടത് എന്ന് ചോദിക്കാമോ?"
                )
            elif not target_record and prescribed_records and (med_intent in ("INTENT_DOSE", "INTENT_TIMING") or has_med_keywords):
                med_list_str = ", ".join([f"{p.get('name', 'മരുന്ന്')} ({p.get('dosage', '')})" for p in prescribed_records])
                direct_med_reply = (
                    f"കെയർഗിവർ നൽകിയ വിവരങ്ങൾ പ്രകാരം {salutation}ന്റെ ലിസ്റ്റിൽ താഴെ പറയുന്ന മരുന്നുകളുണ്ട്: {med_list_str}. "
                    "ഇതിൽ ഏത് മരുന്നിനെക്കുറിച്ചാണ് അറിയേണ്ടത് എന്ന് പറയാമോ?"
                )
            elif not target_record and not prescribed_records and not active_ocr:
                direct_med_reply = (
                    f"{salutation}, നിങ്ങളുടെ പേരിൽ നിലവിൽ മരുന്നുകളൊന്നും കെയർഗിവർ രജിസ്റ്റർ ചെയ്തിട്ടില്ല. "
                    "വിവരങ്ങൾ അറിയാൻ ദയവായി കെയർഗിവറോട് ഡാഷ്‌ബോർഡിൽ മരുന്ന് ചേർക്കാൻ പറയുക കേട്ടോ."
                )

        ack_text = "മനസ്സിലായി, നിർദേശങ്ങൾ ഞാൻ പാലിക്കാം."

        diary_outcome = None
        if not direct_med_reply and ddi_result is None and db is not None:
            try:
                diary_outcome = await process_conversational_health_diary(
                    db=db,
                    elder_id=elder_id,
                    user_msg=user_msg,
                    message_id=request.message_id,
                    recent_history=merged_history,
                    llm_client=client,
                    model_name=MODEL_NAME,
                )
            except Exception as diary_err:
                print(f"Health diary extraction notice: {diary_err}")

        if direct_med_reply:
            reply_text = direct_med_reply
        else:
            # Build multi-turn conversational contents
            contents = []

            if diary_outcome and diary_outcome.needs_clarification and diary_outcome.clarification_prompt:
                diary_ctx = (
                    "[Health Diary Clarification Context: The elder mentioned a health reading or intake "
                    "that was ambiguous or incomplete. Do NOT guess or assume a number. Gently ask this "
                    f"clarification question naturally in your reply: {diary_outcome.clarification_prompt}]"
                )
                contents.append(types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=diary_ctx)]
                ))
                contents.append(types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=ack_text)]
                ))
            elif diary_outcome and diary_outcome.saved_status in ("created", "corrected"):
                action_word = "corrected" if diary_outcome.saved_status == "corrected" else "saved"
                diary_ctx = (
                    f"[Health Diary Context: Confirmed health fields ({list(diary_outcome.validated_fields.keys())}) "
                    f"for {diary_outcome.target_date} were {action_word}. Acknowledge warmly and briefly as part of "
                    "natural conversation without sounding clinical or robotic.]"
                )
                contents.append(types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=diary_ctx)]
                ))
                contents.append(types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=ack_text)]
                ))

            # Clinical context note: verified DDI check or identified/prescribed medicine
            if ddi_result is not None:
                ddi_context_note = _build_ddi_clinical_context(ddi_result)
                contents.append(types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=ddi_context_note)]
                ))
                contents.append(types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=ack_text)]
                ))
            elif target_record:
                dose_info = f"Prescribed: {target_record.get('dosage')}, schedule: {target_record.get('schedules')}, instructions: {target_record.get('instructions')}"
                context_note = (
                    f"[Clinical Context: The elder's caregiver has prescribed medicine: '{target_name}'. "
                    f"{dose_info}. If the elder asks follow-up questions about this medicine or confirms it, "
                    "you MUST strictly adhere to this exact prescription. NEVER invent, alter, or guess any different dosage or schedule.]"
                )
                contents.append(types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=context_note)]
                ))
                contents.append(types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=ack_text)]
                ))
            elif active_ocr and active_ocr.get("matched_medicine"):
                med_name = active_ocr["matched_medicine"]
                gen_name = active_ocr.get("generic_name", "")
                context_note = (
                    f"[Clinical Context: The elder scanned/identified their medicine: '{med_name}' ({gen_name}). "
                    "Respond accurately, lovingly, and safely using this context. Never invent dosages.]"
                )
                contents.append(types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=context_note)]
                ))
                contents.append(types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=ack_text)]
                ))

            if merged_history:
                for h in merged_history[-30:]:
                    role = "user" if h.get("role") == "user" else "model"
                    contents.append(types.Content(
                        role=role,
                        parts=[types.Part.from_text(text=h.get("text", ""))]
                    ))
            contents.append(types.Content(
                role="user",
                parts=[types.Part.from_text(text=user_msg)]
            ))

            # Disable thinking tokens to prevent thought leakage and ensure full output token budget
            gen_temp = 0.2 if ddi_result is not None else 0.7
            config_kwargs = {
                "system_instruction": personalized_prompt,
                "temperature": gen_temp,
                "max_output_tokens": 1024,
            }
            try:
                config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
            except Exception:
                pass
            gen_config = types.GenerateContentConfig(**config_kwargs)

            reply_text = ""
            for m in candidate_models:
                try:
                    def _invoke(model_name=m):
                        try:
                            return client.models.generate_content(
                                model=model_name,
                                contents=contents,
                                config=gen_config,
                            )
                        except Exception:
                            fallback_cfg = types.GenerateContentConfig(
                                system_instruction=personalized_prompt,
                                temperature=gen_temp,
                                max_output_tokens=1024,
                            )
                            return client.models.generate_content(
                                model=model_name,
                                contents=contents,
                                config=fallback_cfg,
                            )

                    response = await asyncio.to_thread(_invoke)
                    if response:
                        extracted = _extract_clean_reply_from_response(response)
                        if extracted:
                            reply_text = extracted
                            break
                except Exception as model_err:
                    print(f"Model {m} failed: {model_err}")
                    continue

            if not reply_text:
                if ddi_result is not None:
                    is_eng = sum(1 for c in user_msg if 'a' <= c.lower() <= 'z') > len(user_msg) * 0.4
                    reply_text = _build_ddi_fallback_reply(
                        ddi_result=ddi_result,
                        salutation=salutation,
                        is_english=is_eng,
                    )
                elif unprescribed_med:
                    is_eng = sum(1 for c in user_msg if 'a' <= c.lower() <= 'z') > len(user_msg) * 0.4
                    reply_text = build_unprescribed_precautionary_statement(
                        med_name=unprescribed_med,
                        salutation=salutation,
                        is_english=is_eng,
                    )
                elif is_explicit_med_intent or has_med_keywords:
                    if prescribed_records:
                        med_list_str = ", ".join([f"{p.get('name', 'മരുന്ന്')} ({p.get('dosage', '')})" for p in prescribed_records])
                        reply_text = f"കെയർഗിവർ നൽകിയ വിവരങ്ങൾ പ്രകാരം നിങ്ങളുടെ കുറിപ്പടിയിലുള്ള മരുന്നുകൾ ഇവയാണ്: {med_list_str}."
                    else:
                        reply_text = "നിങ്ങൾക്ക് ആവശ്യമുള്ള മരുന്നിന്റെ വിവരങ്ങൾ കെയർഗിവറോട് ചോദിച്ച് ഞാൻ ഉടൻ പറഞ്ഞുതരാം കേട്ടോ."
                else:
                    reply_text = _generate_conversational_fallback(user_msg, elder_id, salutation, fallback_text)

        # Cache text with deterministic SHA256 hash so replays always find cached audio
        audio_id = hashlib.sha256(reply_text.encode("utf-8")).hexdigest()[:16]
        tts_text_cache[audio_id] = reply_text
        if len(tts_text_cache) > 400:
            tts_text_cache.pop(next(iter(tts_text_cache)), None)

        audio_url = f"/api/tts/stream/{audio_id}"

        # Pre-synthesize and cache audio bytes right away for instantaneous client audio streaming
        try:
            audio_bytes = await _generate_tts_audio(reply_text)
            audio_data_cache[audio_id] = audio_bytes
            if len(audio_data_cache) > 400:
                audio_data_cache.pop(next(iter(audio_data_cache)), None)
        except Exception as tts_err:
            print(f"Pre-generating TTS audio warning: {tts_err}")

        assistant_message_id = (
            f"{request.message_id}_a"
            if request.message_id
            else f"msg_{elder_id}_{int(datetime.now(timezone.utc).timestamp()*1000)}_a"
        )
        effective_interaction_type = (
            request.interaction_type
            or (
                "system_initiated"
                if med_intent in ("INTENT_ACKNOWLEDGE_TAKEN", "INTENT_ACKNOWLEDGE_NOT_TAKEN", "INTENT_ACKNOWLEDGE_POSTPONE")
                else "user_initiated"
            )
        )
        effective_interaction_source = request.interaction_source or "unknown"

        turn_dt = datetime.now(timezone.utc)
        user_ts = turn_dt.isoformat()
        assistant_ts = (turn_dt + timedelta(milliseconds=1)).isoformat()

        # Persist conversation to central database before evaluating post-turn reminder boundary
        await asyncio.to_thread(
            _record_messages_to_central_db,
            elder_id,
            session_id,
            request.message.strip(),
            reply_text,
            audio_url,
            request.message_id,
            assistant_message_id,
            effective_interaction_type,
            effective_interaction_source,
            user_ts,
            assistant_ts,
        )

        follow_ups = await proactive_engine.finalize_chat_turn(
            elder_id=elder_id,
            session_id=session_id,
            user_msg=user_msg,
            active_checkin_id=active_checkin_id,
            now_dt=turn_dt + timedelta(milliseconds=2),
        )

        return ChatResponse(
            response=reply_text,
            audio_url=audio_url,
            message_id=assistant_message_id,
            session_id=session_id,
            timestamp=assistant_ts,
            follow_up_messages=follow_ups,
            reminder_action=reminder_action_info,
        )

    except Exception as e:
        print("Gemini API error:", e)
        raise HTTPException(
            status_code=500,
            detail="Gemini API request failed"
        )
    finally:
        proactive_engine.clear_in_flight(elder_id)


# ---------------------------------------------------------
# TTS ENDPOINTS
# ---------------------------------------------------------

@app.get("/api/tts/stream/{audio_id}")
@app.get("/tts/stream/{audio_id}")
async def tts_stream_by_id(
    audio_id: str,
    fallback_text: Optional[str] = Query(None, description="Fallback text if audio ID was evicted")
):
    if audio_id in audio_data_cache:
        return Response(
            content=audio_data_cache[audio_id],
            media_type="audio/mpeg",
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "*",
                "Cache-Control": "public, max-age=86400",
                "Accept-Ranges": "bytes",
            },
        )

    text = tts_text_cache.get(audio_id) or fallback_text
    if not text:
        raise HTTPException(status_code=404, detail="Audio expired or text missing")

    audio_bytes = await _generate_tts_audio(text)
    audio_data_cache[audio_id] = audio_bytes
    if len(audio_data_cache) > 400:
        audio_data_cache.pop(next(iter(audio_data_cache)), None)

    return Response(
        content=audio_bytes,
        media_type="audio/mpeg",
        headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "*",
            "Cache-Control": "public, max-age=86400",
            "Accept-Ranges": "bytes",
        },
    )


@app.get("/api/tts")
@app.get("/tts")
async def tts_endpoint_get(
    text: str = Query(..., description="Text to synthesize to speech"),
    lang: str = Query("ml", description="Language code")
):
    audio_bytes = await _generate_tts_audio(text, lang)
    return Response(
        content=audio_bytes,
        media_type="audio/mpeg",
        headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "*",
            "Cache-Control": "public, max-age=86400",
            "Accept-Ranges": "bytes",
        },
    )


@app.post("/api/tts")
@app.post("/tts")
async def tts_endpoint_post(payload: TtsRequest):
    audio_bytes = await _generate_tts_audio(payload.text, payload.lang)
    return Response(
        content=audio_bytes,
        media_type="audio/mpeg",
        headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "*",
            "Cache-Control": "public, max-age=86400",
            "Accept-Ranges": "bytes",
        },
    )


@app.options("/api/tts")
@app.options("/tts")
@app.options("/api/tts/stream/{audio_id}")
@app.options("/tts/stream/{audio_id}")
async def tts_options():
    return Response(
        status_code=200,
        headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "*",
        },
    )


_bind_proactive_runtime()
