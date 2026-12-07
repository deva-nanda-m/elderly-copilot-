"""
Medication Reminder System & Schedule API Router.
Integrates with the Proactive Care Engine, Central Database,
and Gemini API for natural Malayalam reminder generation.
"""

import os
import re
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Dict, Any
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Header, status
from pydantic import BaseModel

try:
    from database.mongodb import get_central_db
    from database.schemas import (
        Medicine,
        MedicationLog,
        MedicationReminderHistoryItem,
        CreateReminderRequest,
        AcknowledgeReminderRequest,
        GenerateReminderMessageRequest,
        DeliveryStatus,
        AdherenceStatus,
    )
    from auth.security import decode_access_token
except ImportError:
    from backend.database.mongodb import get_central_db
    from backend.database.schemas import (
        Medicine,
        MedicationLog,
        MedicationReminderHistoryItem,
        CreateReminderRequest,
        AcknowledgeReminderRequest,
        GenerateReminderMessageRequest,
        DeliveryStatus,
        AdherenceStatus,
    )
    from backend.auth.security import decode_access_token

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

logger = logging.getLogger("medications.router")

router = APIRouter(prefix="/api/medications", tags=["Medications & Proactive Reminders"])

# In-memory cache for generated Malayalam reminder messages to avoid repeated Gemini calls
# Key: f"{user_id}_{med_name}_{dosage}_{scheduled_time}" -> reminder_text
_reminder_message_cache: Dict[str, str] = {}

# -----------------------------------------------------------------------------
# AUTHENTICATION & ACCESS VERIFICATION
# -----------------------------------------------------------------------------

def get_optional_current_user_id(authorization: Optional[str] = Header(None)) -> Optional[str]:
    """Extracts elder_id or caregiver_id from the Bearer token if provided."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization.split(" ", 1)[1].strip()
    payload = decode_access_token(token)
    if not payload:
        return None
    return payload.get("sub") or payload.get("elder_id") or payload.get("caregiver_id")


def _verify_user_access(user_id: str, caller_id: Optional[str]):
    """
    Enforces that caller can only view their own medication records
    unless caller is an authorized linked caregiver.
    """
    if not caller_id:
        # If no auth header passed, allow for local offline sync or direct client requests
        return
    if caller_id == user_id:
        return

    # Check if caller is an authorized caregiver
    db = get_central_db()
    if db.is_caregiver_authorized_for_elder(caller_id, user_id):
        return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"Access forbidden: caller '{caller_id}' is not authorized to access medications for user '{user_id}'.",
    )


# -----------------------------------------------------------------------------
# TIME PARSING & DUE EVALUATION
# -----------------------------------------------------------------------------

def parse_time_slot(time_str: str) -> Optional[tuple[int, int]]:
    """Parses 12-hour or 24-hour time strings into (hour, minute)."""
    clean = time_str.strip().upper().replace(" ", "")
    # 24h format
    m24 = re.match(r"^(\d{1,2}):(\d{2})$", clean)
    if m24:
        h, m = int(m24.group(1)), int(m24.group(2))
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    # 12h format
    m12 = re.match(r"^(\d{1,2}):(\d{2})(AM|PM)$", clean)
    if m12:
        h, m, p = int(m12.group(1)), int(m12.group(2)), m12.group(3)
        if 1 <= h <= 12 and 0 <= m < 60:
            if p == "PM" and h < 12:
                h += 12
            if p == "AM" and h == 12:
                h = 0
            return h, m
    return None


def is_time_due(scheduled_str: str, target_hour: int, target_min: int, grace_minutes: int = 5) -> bool:
    """Checks if scheduled time is due within a grace period window."""
    parsed = parse_time_slot(scheduled_str)
    if not parsed:
        return False
    h, m = parsed
    sched_total = h * 60 + m
    curr_total = target_hour * 60 + target_min
    diff = (curr_total - sched_total + 1440) % 1440
    return 0 <= diff <= grace_minutes


# -----------------------------------------------------------------------------
# GEMINI MALAYALAM REMINDER GENERATOR
# -----------------------------------------------------------------------------

def build_fallback_malayalam_reminder(
    medicine_name: str,
    dosage: str,
    scheduled_time: str,
    elder_salutation: str = "അപ്പൂപ്പാ",
    medicines: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Deterministic fallback Malayalam template if Gemini is unavailable."""
    if medicines and len(medicines) > 1:
        med_parts = []
        for m in medicines:
            m_name = m.get("name") or m.get("medicine_name") or "മരുന്ന്"
            m_dose = m.get("dosage") or ""
            med_parts.append(f"{m_name} ({m_dose})" if m_dose else m_name)
        joined_meds = ", ".join(med_parts)
        return f"{elder_salutation}, ഇപ്പോൾ നിങ്ങളുടെ മരുന്നുകൾ കഴിക്കേണ്ട സമയമായി: {joined_meds}. മരുന്നുകൾ കഴിച്ചോ?"
    else:
        dose_part = f" {dosage}" if dosage else ""
        return f"{elder_salutation}, ഇപ്പോൾ നിങ്ങളുടെ {medicine_name}{dose_part} കഴിക്കേണ്ട സമയമായി. മരുന്ന് കഴിച്ചോ?"


def generate_malayalam_reminder_text(
    medicine_name: str,
    dosage: str,
    scheduled_time: str,
    elder_salutation: str = "അപ്പൂപ്പാ",
    medicines: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """
    Generates a natural, conversational Malayalam medication reminder using Gemini.
    Strictly preserves medicine names and dosages without medical speculation.
    Uses in-memory cache to never invoke Gemini repeatedly for identical reminders.
    """
    cache_key = f"{medicine_name}::{dosage}::{scheduled_time}::{elder_salutation}::{len(medicines or [])}"
    if cache_key in _reminder_message_cache:
        return _reminder_message_cache[cache_key]

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key or not genai:
        msg = build_fallback_malayalam_reminder(medicine_name, dosage, scheduled_time, elder_salutation, medicines)
        _reminder_message_cache[cache_key] = msg
        return msg

    try:
        client = genai.Client(api_key=api_key)
        model_name = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")

        if medicines and len(medicines) > 1:
            med_lines = "\n".join([
                f"- {m.get('name') or m.get('medicine_name')}: {m.get('dosage') or 'Prescribed'}"
                for m in medicines
            ])
            prompt = (
                "You are a friendly, loving Malayalam-speaking elderly care assistant (like an affectionate grandson).\n"
                "Generate a short and natural Malayalam medication reminder for multiple medicines due at the same time.\n\n"
                f"Medicines:\n{med_lines}\n"
                f"Scheduled time: {scheduled_time}\n"
                f"Elder salutation: {elder_salutation}\n\n"
                "Instructions:\n"
                "- Use simple, warm, conversational Malayalam.\n"
                f"- Address the elderly user politely and warmly as '{elder_salutation}'.\n"
                "- Sound like a caring companion rather than a formal notification.\n"
                "- Preserve the exact medicine names and dosages listed above.\n"
                "- Clearly mention each medicine without confusing them.\n"
                "- End by gently asking in Malayalam whether they have taken the medicines (e.g., 'കഴിച്ചോ?').\n"
                "- Do not add medical advice.\n"
                "- Do not change or infer dosage.\n"
                "- Do not suggest taking an extra dose.\n"
                "- Provide between 1 and 3 concise sentences.\n"
                "- Generate ONLY the spoken Malayalam reminder text."
            )
        else:
            prompt = (
                "You are a friendly, loving Malayalam-speaking elderly care assistant (like an affectionate grandson).\n"
                "Generate a short and natural Malayalam medication reminder.\n\n"
                f"Medicine name: {medicine_name}\n"
                f"Dosage: {dosage}\n"
                f"Scheduled time: {scheduled_time}\n"
                f"Elder salutation: {elder_salutation}\n\n"
                "Instructions:\n"
                "- Use simple, warm, conversational Malayalam.\n"
                f"- Address the elderly user politely and warmly as '{elder_salutation}'.\n"
                "- Sound like a caring companion rather than a formal notification.\n"
                "- Preserve the exact medicine name and dosage.\n"
                "- End by gently asking in Malayalam whether they have taken the medicine (e.g., 'കഴിച്ചോ?').\n"
                "- Do not add medical advice.\n"
                "- Do not change or infer dosage.\n"
                "- Do not suggest taking an extra dose.\n"
                "- Provide between 1 and 2 concise sentences.\n"
                "- Generate ONLY the spoken Malayalam reminder text."
            )

        import concurrent.futures
        cfg_kwargs: Dict[str, Any] = {"temperature": 0.3, "max_output_tokens": 250}
        if types is not None and hasattr(types, "ThinkingConfig"):
            try:
                cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
            except Exception:
                pass
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                client.models.generate_content,
                model=model_name,
                contents=[prompt],
                config=types.GenerateContentConfig(**cfg_kwargs)
            )
            response = future.result(timeout=2.0)
        if response and response.text and response.text.strip():
            cleaned = response.text.strip().replace('"', '').replace("'", "")
            expected_names = (
                [str(m.get("name") or m.get("medicine_name") or "").strip() for m in medicines]
                if medicines and len(medicines) > 1
                else [str(medicine_name or "").strip()]
            )
            if all((not nm or nm.lower() in cleaned.lower()) for nm in expected_names):
                _reminder_message_cache[cache_key] = cleaned
                return cleaned
    except Exception as ex:
        logger.warning(f"Gemini reminder generation fallback: {ex}")

    fallback = build_fallback_malayalam_reminder(medicine_name, dosage, scheduled_time, elder_salutation, medicines)
    _reminder_message_cache[cache_key] = fallback
    return fallback


# -----------------------------------------------------------------------------
# 1. GET /api/medications/schedule/{user_id}
# -----------------------------------------------------------------------------

@router.get(
    "/schedule/{user_id}",
    summary="Retrieve active medication schedule for an elder",
)
def get_medication_schedule(
    user_id: str,
    caller_id: Optional[str] = Depends(get_optional_current_user_id),
):
    """
    Retrieves all active prescribed medicines and recurrence schedules for the user.
    """
    _verify_user_access(user_id, caller_id)
    db = get_central_db()
    meds = db.get_medicines(user_id)

    formatted = []
    for m in meds:
        schedules_list = [s.model_dump() if hasattr(s, "model_dump") else s for s in m.schedules]
        formatted.append({
            "medicine_id": m.id,
            "user_id": m.elder_id,
            "name": m.name,
            "dosage": m.dosage,
            "schedules": schedules_list,
            "instructions": m.instructions,
            "frequency": f"{len(schedules_list)} time(s) daily" if schedules_list else "As needed",
            "start_date": m.created_at,
            "end_date": None,
            "is_active": m.is_active,
            "prescribed_by": m.prescribed_by or "Authorized Care Provider",
        })

    return {
        "user_id": user_id,
        "count": len(formatted),
        "medications": formatted,
    }


# -----------------------------------------------------------------------------
# 2. GET /api/medications/due/{user_id}
# -----------------------------------------------------------------------------

@router.get(
    "/due/{user_id}",
    summary="Identify due medicines and generate conversational reminder",
)
def get_due_medications(
    user_id: str,
    target_time: Optional[str] = Query(None, description="Optional target time e.g. '08:00' or '08:00 AM' (defaults to current time in Asia/Kolkata)"),
    caller_id: Optional[str] = Depends(get_optional_current_user_id),
):
    """
    Evaluates medication schedules against current or target time,
    identifying due medicines and generating friendly Malayalam reminders.
    Handles multiple medicines due simultaneously.
    """
    _verify_user_access(user_id, caller_id)
    db = get_central_db()

    # Determine elder salutation
    salutation = "അപ്പൂപ്പാ"
    elder_obj = db.get_elder_by_id(user_id)
    if elder_obj:
        g = (elder_obj.gender or "").lower()
        if g == "female":
            salutation = "അമ്മൂമ്മേ"
        elif g == "male":
            salutation = "അപ്പൂപ്പാ"
        else:
            salutation = "പ്രിയപ്പെട്ടവരേ"

    # Evaluate target hour and minute
    if target_time:
        parsed_target = parse_time_slot(target_time)
        if parsed_target:
            target_h, target_m = parsed_target
        else:
            now_dt = datetime.now(timezone(timedelta(hours=5, minutes=30)))
            target_h, target_m = now_dt.hour, now_dt.minute
    else:
        now_dt = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        target_h, target_m = now_dt.hour, now_dt.minute

    meds = db.get_medicines(user_id)
    due_items = []

    for m in meds:
        if not m.is_active:
            continue
        for s in m.schedules:
            time_val = s.time_of_day if hasattr(s, "time_of_day") else (s.get("time") or s.get("time_of_day"))
            if not time_val:
                continue
            if is_time_due(time_val, target_h, target_m):
                due_items.append({
                    "medication_id": m.id,
                    "medicine_name": m.name,
                    "name": m.name,
                    "dosage": m.dosage,
                    "scheduled_time": time_val,
                    "instructions": m.instructions,
                    "meal_relation": getattr(s, "meal_relation", None) or (s.get("meal_relation") if isinstance(s, dict) else None),
                })

    if not due_items:
        return {
            "user_id": user_id,
            "has_due": False,
            "count": 0,
            "due_medications": [],
            "reminder_message": None,
        }

    # Generate natural Malayalam reminder message
    if len(due_items) == 1:
        single = due_items[0]
        rem_msg = generate_malayalam_reminder_text(
            medicine_name=single["medicine_name"],
            dosage=single["dosage"],
            scheduled_time=single["scheduled_time"],
            elder_salutation=salutation,
        )
    else:
        med_objs = [{"name": d["medicine_name"], "dosage": d["dosage"]} for d in due_items]
        rem_msg = generate_malayalam_reminder_text(
            medicine_name=due_items[0]["medicine_name"],
            dosage=due_items[0]["dosage"],
            scheduled_time=due_items[0]["scheduled_time"],
            elder_salutation=salutation,
            medicines=med_objs,
        )

    return {
        "user_id": user_id,
        "has_due": True,
        "count": len(due_items),
        "due_medications": due_items,
        "reminder_message": rem_msg,
    }


# -----------------------------------------------------------------------------
# 3. POST /api/medications/generate-message
# -----------------------------------------------------------------------------

@router.post(
    "/generate-message",
    summary="Generate natural Malayalam reminder message using Gemini with fallback",
)
def generate_reminder_message(payload: GenerateReminderMessageRequest):
    """
    Generates a conversational Malayalam reminder text adhering strictly to
    the prespecified prompt and safety constraints.
    """
    msg = generate_malayalam_reminder_text(
        medicine_name=payload.medicine_name,
        dosage=payload.dosage,
        scheduled_time=payload.scheduled_time,
        elder_salutation=payload.elder_salutation or "അമ്മേ",
        medicines=payload.medicines,
    )
    return {
        "ok": True,
        "reminder_message": msg,
        "message": msg,
        "medicine_name": payload.medicine_name,
        "dosage": payload.dosage,
    }


# -----------------------------------------------------------------------------
# 4. POST /api/medications/reminders
# -----------------------------------------------------------------------------

@router.post(
    "/reminders",
    summary="Create or register a reminder history instance",
)
def create_reminder_instance(
    payload: CreateReminderRequest,
    caller_id: Optional[str] = Depends(get_optional_current_user_id),
):
    """
    Registers a reminder instance before delivery, tracking delivery status
    and initial adherence status ('not_acknowledged').
    """
    _verify_user_access(payload.user_id, caller_id)
    db = get_central_db()
    now_iso = datetime.now(timezone.utc).isoformat()

    r_id = payload.reminder_id or f"rem_{payload.user_id}_{int(datetime.now(timezone.utc).timestamp()*1000)}"
    message = payload.reminder_message
    if not message:
        message = generate_malayalam_reminder_text(
            medicine_name=payload.medicine_name,
            dosage=payload.dosage,
            scheduled_time=payload.scheduled_datetime,
        )

    item = MedicationReminderHistoryItem(
        reminder_id=r_id,
        user_id=payload.user_id,
        medication_id=payload.medication_id,
        medicine_name=payload.medicine_name,
        dosage=payload.dosage,
        scheduled_datetime=payload.scheduled_datetime,
        notification_delivered_at=now_iso if payload.delivery_status == "delivered" else None,
        acknowledged_at=None,
        reminder_message=message,
        delivery_status=payload.delivery_status or "pending",
        adherence_status="not_acknowledged",
        scheduled_time=payload.scheduled_time,
        parent_reminder_id=payload.parent_reminder_id,
        created_at=now_iso,
        updated_at=now_iso,
    )
    db.save_reminder_history(item)
    return {"ok": True, "reminder": item.model_dump()}


# -----------------------------------------------------------------------------
# 5. POST /api/medications/reminders/{reminder_id}/acknowledge
# -----------------------------------------------------------------------------

@router.post(
    "/reminders/{reminder_id}/acknowledge",
    summary="Record elder adherence response for a reminder",
)
def acknowledge_reminder(
    reminder_id: str,
    payload: AcknowledgeReminderRequest,
    caller_id: Optional[str] = Depends(get_optional_current_user_id),
):
    """
    Records whether medicine was taken, not taken, or postponed.
    Updates reminder history and appends to medication logs.
    """
    db = get_central_db()
    existing = db.get_reminder_history_by_id(reminder_id)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Reminder with ID '{reminder_id}' not found.",
        )

    _verify_user_access(existing.user_id, caller_id)

    status_val = payload.adherence_status.lower().strip()
    if status_val not in ("taken", "not_taken", "postponed", "remind_later", "snoozed", "skipped"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid adherence status '{payload.adherence_status}'. Must be 'taken', 'not_taken', 'postponed', or 'remind_later'.",
        )
    # Normalize 'snoozed' / 'remind_later' -> 'postponed', 'skipped' -> 'not_taken'
    normalized_status = (
        "taken"
        if status_val == "taken"
        else ("postponed" if status_val in ("postponed", "snoozed", "remind_later") else "not_taken")
    )

    updated = db.acknowledge_reminder_history(
        reminder_id=reminder_id,
        adherence_status=normalized_status,
        ack_at=payload.acknowledged_at,
        notes=payload.notes,
        snooze_minutes=payload.snooze_minutes,
    )

    # Friendly conversational feedback
    if normalized_status == "taken":
        speech = "മിടുക്കൻ! മരുന്ന് കഴിച്ച വിവരം ഞാൻ കുറിച്ചു വെച്ചിട്ടുണ്ട്."
    elif normalized_status == "postponed":
        mins = payload.snooze_minutes or (updated.snooze_minutes if updated and updated.snooze_minutes else 10)
        speech = f"ശരി, ഞാൻ {mins} മിനിറ്റ് കഴിഞ്ഞ് വീണ്ടും ഓർമ്മിപ്പിക്കാം."
    else:
        speech = "ശരി, ഞാൻ ഇത് കുറിച്ചു വെച്ചിട്ടുണ്ട്. സമയം കിട്ടുമ്പോൾ കഴിക്കാൻ മറക്കരുതേ. എന്തെങ്കിലും അസ്വസ്ഥതകൾ ഉണ്ടെങ്കിൽ ഉടൻ പറയണേ."

    return {
        "ok": True,
        "adherence_status": normalized_status,
        "reminder": updated.model_dump() if updated else None,
        "spoken_response": speech,
    }


# -----------------------------------------------------------------------------
# 6. GET /api/medications/reminder-history/{user_id}
# -----------------------------------------------------------------------------

@router.get(
    "/reminder-history/{user_id}",
    summary="Retrieve medication reminder history for an elder",
)
def get_reminder_history(
    user_id: str,
    limit: int = Query(50, ge=1, le=200),
    caller_id: Optional[str] = Depends(get_optional_current_user_id),
):
    """
    Returns delivered/pending reminder history and adherence records for the elder.
    """
    _verify_user_access(user_id, caller_id)
    db = get_central_db()
    history = db.get_reminder_history(user_id, limit=limit)
    return {
        "user_id": user_id,
        "count": len(history),
        "history": [h.model_dump() for h in history],
    }
