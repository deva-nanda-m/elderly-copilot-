"""
Conversation-Driven Health Diary Extractor & Validator.

Reuses the existing Gemini client (no separate LLM or form) to extract,
validate, clarify, and store structured Health Diary entries from normal
elder conversations and Proactive Care check-in replies.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

try:
    from google.genai import types
except ImportError:
    types = None

logger = logging.getLogger("health_diary")

LOCAL_TZ = timezone(timedelta(hours=5, minutes=30))  # Asia/Kolkata


@dataclass
class DiaryExtractionOutcome:
    """Result of analyzing an elder utterance for Health Diary records."""
    has_health_content: bool = False
    target_date: Optional[str] = None
    validated_fields: Dict[str, Any] = field(default_factory=dict)
    is_correction: bool = False
    needs_clarification: bool = False
    clarification_prompt: Optional[str] = None
    saved_status: Optional[str] = None  # created, corrected, duplicate, skipped_uncertain
    saved_entry_id: Optional[str] = None
    confidence: Optional[float] = None


_HEALTH_CUE_KEYWORDS = (
    # Blood pressure
    "bp", "blood pressure", "pressure", "systolic", "diastolic", "mmhg",
    "ബിപി", "പ്രഷർ", "ബ്ലഡ് പ്രഷർ", "രക്തസമ്മർദ്ദം",
    # Blood sugar
    "sugar", "glucose", "diabetes", "fasting", "ppbs", "fbs", "rbs", "mg/dl",
    "ഷുഗർ", "ഗ്ലൂക്കോസ്", "പ്രമേഹം", "പഞ്ചസാര",
    # Water intake
    "water", "glass", "glasses", "ml", "liter", "litre", "hydrated", "hydration", "drank",
    "വെള്ളം", "ഗ്ലാസ്", "ലിറ്റർ", "കുടിച്ചു",
    # Sleep
    "sleep", "slept", "insomnia", "awake", "nap", "hours",
    "ഉറക്കം", "ഉറങ്ങി", "ഉറങ്ങിയില്ല", "മണിക്കൂർ",
    # Physical activity
    "walk", "walked", "steps", "exercise", "yoga", "stretch", "active", "stroll",
    "നടന്നു", "നടക്കാൻ", "വ്യായാമം", "ചുവടുകൾ",
    # Meals
    "breakfast", "lunch", "dinner", "meal", "eat", "ate", "food", "rice", "idli", "dosa", "kanji", "chapati",
    "ഭക്ഷണം", "കഴിച്ചു", "ചോറ്", "കഞ്ഞി", "ഇഡ്ഡലി", "ദോശ", "പ്രഭാതഭക്ഷണം", "ഉച്ചഭക്ഷണം", "അത്താഴം",
    # General wellbeing / pain / correction
    "pain", "ache", "headache", "tired", "weak", "dizzy", "feeling", "wellbeing",
    "വേദന", "ക്ഷീണം", "തലകറക്കം", "സുഖം", "വയ്യ",
    "actually", "correction", "wrong", "mistake", "meant", "തെറ്റി", "അല്ല", "മാറ്റി",
)

_BP_PATTERN = re.compile(r"\b(\d{2,3})\s*/\s*(\d{2,3})\b")


def has_health_diary_cue(
    user_msg: str,
    recent_history: Optional[List[Dict[str, str]]] = None,
) -> bool:
    """Fast pre-filter so non-health casual chat incurs zero extra LLM calls."""
    text_lower = (user_msg or "").lower()
    if any(kw in text_lower for kw in _HEALTH_CUE_KEYWORDS):
        return True
    if _BP_PATTERN.search(text_lower):
        return True

    # Check if the immediately preceding assistant message asked a health/check-in question
    if recent_history:
        for msg in reversed(recent_history[-3:]):
            if msg.get("role") in ("model", "assistant"):
                prev_lower = (msg.get("text") or "").lower()
                if any(kw in prev_lower for kw in _HEALTH_CUE_KEYWORDS):
                    return True
                break
    return False


def resolve_target_date(raw_date: Optional[str], now_local: datetime) -> Optional[str]:
    """
    Validates or resolves an explicit date string. Never invents dates or accepts future dates.
    Defaults to today_local only if raw_date is None/'today'.
    """
    today = now_local.date()
    if raw_date is None or str(raw_date).strip().lower() in ("", "none", "null", "today"):
        return today.isoformat()

    cleaned = str(raw_date).strip().lower()
    if cleaned == "yesterday":
        return (today - timedelta(days=1)).isoformat()

    try:
        parsed = datetime.strptime(cleaned[:10], "%Y-%m-%d").date()
        if parsed > today:
            return None
        return parsed.isoformat()
    except ValueError:
        return None


def _is_english_text(text: str) -> bool:
    mal = len(re.findall(r"[\u0D00-\u0D7F]", text or ""))
    eng = len(re.findall(r"[A-Za-z]", text or ""))
    return eng > mal


def _deterministic_fallback_extract(
    user_msg: str,
    recent_history: Optional[List[Dict[str, str]]],
    now_local: datetime,
) -> Dict[str, Any]:
    """
    Conservative rule-based fallback extractor used when Gemini client is unavailable
    (e.g. offline tests). Never guesses uncertain values.
    """
    text = (user_msg or "").strip()
    lower = text.lower()
    out: Dict[str, Any] = {
        "has_health_content": False,
        "date": "today",
        "is_correction": False,
        "needs_clarification": False,
        "clarification_reason": None,
        "confidence": 0.85,
        "fields": {},
    }

    if any(w in lower for w in ("yesterday", "ഇന്നലെ")):
        out["date"] = (now_local.date() - timedelta(days=1)).isoformat()

    if any(w in lower for w in ("actually", "instead", "not ", "mistake", "wrong", "meant", "തെറ്റി", "അല്ല")):
        out["is_correction"] = True

    uncertain_markers = ("maybe", "around", "roughly", "probably", "not sure", "don't remember", "അറിയില്ല", "ഏകദേശം", "തോന്നുന്നു")
    if any(u in lower for u in uncertain_markers):
        # If there's an explicit uncertainty cue with health words, ask instead of storing
        if has_health_diary_cue(text, recent_history):
            out["has_health_content"] = True
            out["needs_clarification"] = True
            out["clarification_reason"] = "uncertain_reading"
            return out

    fields: Dict[str, Any] = {}

    # 1. Blood pressure: e.g. 120/80
    bp_match = _BP_PATTERN.search(text)
    if bp_match:
        sys_v = int(bp_match.group(1))
        dia_v = int(bp_match.group(2))
        fields["bp_systolic"] = sys_v
        fields["bp_diastolic"] = dia_v
    elif any(w in lower for w in ("bp", "blood pressure", "പ്രഷർ", "ബിപി")):
        # Mentioned BP with only a single number -> ambiguous
        nums = re.findall(r"\b\d{2,3}\b", text)
        if len(nums) == 1:
            out["has_health_content"] = True
            out["needs_clarification"] = True
            out["clarification_reason"] = "incomplete_bp"
            return out

    # 2. Blood sugar
    sugar_match = re.search(
        r"(?:sugar|glucose|fbs|ppbs|rbs|ഷുഗർ|ഗ്ലൂക്കോസ്)[^\d]{0,18}(\d{2,3}(?:\.\d+)?)",
        lower,
    )
    if not sugar_match:
        sugar_match = re.search(r"(\d{2,3}(?:\.\d+)?)\s*(?:mg/dl|mg\s*/\s*dl)", lower)
    if sugar_match:
        fields["blood_sugar"] = float(sugar_match.group(1))
        if any(w in lower for w in ("fasting", "empty stomach", "fbs", "രാവിലെ വെറുംവയറ്റിൽ")):
            fields["blood_sugar_context"] = "fasting"
        elif any(w in lower for w in ("after meal", "after food", "post meal", "ppbs", "ഭക്ഷണത്തിന് ശേഷം")):
            fields["blood_sugar_context"] = "post_meal"
    elif any(w in lower for w in ("sugar", "glucose", "ഷുഗർ")) and any(w in lower for w in ("high", "low", "കൂടി", "കുറഞ്ഞു")) and not re.search(r"\d", text):
        out["has_health_content"] = True
        out["needs_clarification"] = True
        out["clarification_reason"] = "missing_sugar_value"
        return out

    # 3. Water intake
    glass_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:glass|glasses|ഗ്ലാസ്)", lower)
    ml_match = re.search(r"(\d{2,4})\s*ml\b", lower)
    liter_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:liter|liters|litre|litres|ലിറ്റർ)", lower)
    if glass_match:
        fields["water_intake_glasses"] = float(glass_match.group(1))
    elif ml_match:
        fields["water_intake_ml"] = int(ml_match.group(1))
    elif liter_match:
        fields["water_intake_ml"] = int(round(float(liter_match.group(1)) * 1000))

    # 4. Sleep
    sleep_match = re.search(r"(?:slept|sleep|ഉറങ്ങി|ഉറക്കം)[^\d]{0,16}(\d+(?:\.\d+)?)\s*(?:hour|hours|hr|hrs|മണിക്കൂർ)", lower)
    if not sleep_match:
        sleep_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:hour|hours|hr|hrs|മണിക്കൂർ)\s*(?:of\s*)?(?:sleep|slept|ഉറങ്ങി|ഉറക്കം)", lower)
    if not sleep_match and recent_history:
        # Check if previous bot message asked about sleep and elder replied "7 hours"
        prev_bot = next((m.get("text", "").lower() for m in reversed(recent_history[-2:]) if m.get("role") in ("model", "assistant")), "")
        if any(w in prev_bot for w in ("sleep", "ഉറക്കം", "ഉറങ്ങി")):
            hr_only = re.search(r"(\d+(?:\.\d+)?)\s*(?:hour|hours|hr|hrs|മണിക്കൂർ)", lower)
            if hr_only:
                sleep_match = hr_only
    if sleep_match:
        fields["sleep_hours"] = float(sleep_match.group(1))

    if any(w in lower for w in ("slept well", "good sleep", "sound sleep", "നന്നായി ഉറങ്ങി")):
        fields["sleep_quality"] = "good"
    elif any(w in lower for w in ("poor sleep", "bad sleep", "didn't sleep", "did not sleep", "couldn't sleep", "ഉറങ്ങിയില്ല", "ഉറക്കം കിട്ടിയില്ല")):
        fields["sleep_quality"] = "poor"
    elif any(w in lower for w in ("restless", "disturbed sleep", "ഇടയ്ക്ക് ഉണർന്നു")):
        fields["sleep_quality"] = "restless"

    # 5. Physical activity / steps
    steps_match = re.search(r"(\d{2,6})\s*(?:steps|step|ചുവടുകൾ)", lower)
    if steps_match:
        fields["activity_steps"] = int(steps_match.group(1))
    walk_match = re.search(r"(?:walked|walk|exercised|yoga|നടന്നു|വ്യായാമം)[^.!\n]{0,40}", text, re.IGNORECASE)
    if walk_match and any(w in lower for w in ("walk", "walked", "exercise", "yoga", "നടന്നു", "വ്യായാമം")):
        fields["activity_summary"] = walk_match.group(0).strip()

    # 6. Meal information
    meal_food_words = (
        "breakfast", "lunch", "dinner", "meal", "idli", "dosa", "kanji", "rice", "chapati", "food",
        "ഭക്ഷണം", "കഞ്ഞി", "ഇഡ്ഡലി", "ദോശ", "ചോറ്", "പ്രഭാതഭക്ഷണം", "ഉച്ചഭക്ഷണം", "അത്താഴം",
    )
    non_meal_subjects = ("medicine", "tablet", "pill", "sleep", "water", "glass", "bp", "sugar", "pain", "മരുന്ന്", "ഗുളിക", "ഉറക്ക", "വെള്ളം")
    if any(w in lower for w in meal_food_words) or ("ate " in lower and not any(nm in lower for nm in non_meal_subjects)):
        if not any(w in lower for w in ("medicine", "tablet", "pill", "മരുന്ന്", "ഗുളിക")):
            fields["meal_info"] = text[:200]

    # 7. Pain / general wellbeing
    pain_match = re.search(r"(?:pain|വേദന)[^\d]{0,12}(\d{1,2})\s*(?:/\s*10|out of 10)?", lower)
    if pain_match:
        fields["pain_level"] = int(pain_match.group(1))
    elif any(w in lower for w in ("headache", "back pain", "knee pain", "വേദന", "ക്ഷീണം", "തലകറക്കം")):
        fields["notes"] = text[:240]

    if fields:
        out["has_health_content"] = True
        out["fields"] = fields
    return out


def validate_extracted_fields(raw_fields: Dict[str, Any]) -> tuple[Dict[str, Any], Optional[str]]:
    """
    Strictly validates extracted health diary values against clinical sanity bounds.
    Never converts missing fields to 0.
    Returns (validated_fields, clarification_reason_if_invalid).
    """
    if not isinstance(raw_fields, dict):
        return {}, None

    validated: Dict[str, Any] = {}
    clarification_reason: Optional[str] = None

    # Blood Pressure: require both systolic and diastolic with systolic > diastolic
    sys_raw = raw_fields.get("bp_systolic")
    dia_raw = raw_fields.get("bp_diastolic")
    if sys_raw is not None or dia_raw is not None:
        if sys_raw is None or dia_raw is None:
            clarification_reason = "incomplete_bp"
        else:
            try:
                sys_v = int(round(float(sys_raw)))
                dia_v = int(round(float(dia_raw)))
                if 50 <= sys_v <= 260 and 30 <= dia_v <= 160 and sys_v > dia_v:
                    validated["bp_systolic"] = sys_v
                    validated["bp_diastolic"] = dia_v
                else:
                    clarification_reason = "invalid_bp_range"
            except (TypeError, ValueError):
                clarification_reason = "invalid_bp_range"

    # Blood Sugar (mg/dL)
    sugar_raw = raw_fields.get("blood_sugar")
    if sugar_raw is not None:
        try:
            sugar_v = round(float(sugar_raw), 1)
            if 20.0 <= sugar_v <= 600.0:
                validated["blood_sugar"] = sugar_v
                ctx = raw_fields.get("blood_sugar_context")
                if isinstance(ctx, str) and ctx.strip().lower() in ("fasting", "post_meal", "random"):
                    validated["blood_sugar_context"] = ctx.strip().lower()
            else:
                clarification_reason = clarification_reason or "invalid_sugar_range"
        except (TypeError, ValueError):
            clarification_reason = clarification_reason or "invalid_sugar_range"

    # Water intake (must be > 0; never store 0 for missing/unclear)
    glasses_raw = raw_fields.get("water_intake_glasses")
    if glasses_raw is not None:
        try:
            g_v = round(float(glasses_raw), 2)
            if 0 < g_v <= 40:
                validated["water_intake_glasses"] = g_v
        except (TypeError, ValueError):
            pass

    ml_raw = raw_fields.get("water_intake_ml")
    if ml_raw is not None:
        try:
            ml_v = int(round(float(ml_raw)))
            if 50 <= ml_v <= 10000:
                validated["water_intake_ml"] = ml_v
        except (TypeError, ValueError):
            pass

    # Sleep duration (hours > 0 and <= 24) & quality
    sleep_h_raw = raw_fields.get("sleep_hours")
    if sleep_h_raw is not None:
        try:
            sh_v = round(float(sleep_h_raw), 2)
            if 0 < sh_v <= 24:
                validated["sleep_hours"] = sh_v
        except (TypeError, ValueError):
            pass

    sleep_q = raw_fields.get("sleep_quality")
    if isinstance(sleep_q, str) and sleep_q.strip():
        validated["sleep_quality"] = sleep_q.strip()[:80]

    # Physical activity
    steps_raw = raw_fields.get("activity_steps")
    if steps_raw is not None:
        try:
            st_v = int(round(float(steps_raw)))
            if 0 < st_v <= 100000:
                validated["activity_steps"] = st_v
        except (TypeError, ValueError):
            pass

    act_sum = raw_fields.get("activity_summary")
    if isinstance(act_sum, str) and act_sum.strip():
        validated["activity_summary"] = act_sum.strip()[:200]

    # Meal information
    meal = raw_fields.get("meal_info")
    if isinstance(meal, str) and meal.strip():
        validated["meal_info"] = meal.strip()[:240]

    # Mood rating (1-5) & Pain level (0-10)
    mood_raw = raw_fields.get("mood_rating")
    if mood_raw is not None:
        try:
            m_v = int(round(float(mood_raw)))
            if 1 <= m_v <= 5:
                validated["mood_rating"] = m_v
        except (TypeError, ValueError):
            pass

    pain_raw = raw_fields.get("pain_level")
    if pain_raw is not None:
        try:
            p_v = int(round(float(pain_raw)))
            if 0 <= p_v <= 10:
                validated["pain_level"] = p_v
        except (TypeError, ValueError):
            pass

    notes = raw_fields.get("notes")
    if isinstance(notes, str) and notes.strip():
        validated["notes"] = notes.strip()[:300]

    return validated, clarification_reason


def _build_clarification_message(reason: Optional[str], user_msg: str) -> str:
    is_eng = _is_english_text(user_msg)
    if reason in ("incomplete_bp", "invalid_bp_range"):
        if is_eng:
            return "Could you please share both numbers of your blood pressure reading (for example, 120/80) so I can note it accurately?"
        return "കൃത്യമായി കുറിച്ചുവയ്ക്കാൻ ബിപിയുടെ മുകളിലത്തെയും താഴത്തെയും അളവുകൾ രണ്ടും ഒന്ന് പറയാമോ? (ഉദാഹരണത്തിന് 120/80)"
    if reason in ("missing_sugar_value", "invalid_sugar_range"):
        if is_eng:
            return "Could you share the exact blood sugar number in mg/dL (and whether it was fasting or after food)?"
        return "കൃത്യമായി കുറിച്ചുവയ്ക്കാൻ ഷുഗറിന്റെ അളവ് എത്രയാണെന്ന് ഒന്ന് പറയാമോ? ഭക്ഷണത്തിന് മുമ്പോ ശേഷമോ എന്നും പറയണേ."
    if is_eng:
        return "I want to note that down accurately for you—could you please confirm the exact reading or amount?"
    return "അത് കൃത്യമായി രേഖപ്പെടുത്താൻ കൃത്യമായ അളവ് ഒരിക്കൽ കൂടി പറയാമോ?"


async def _extract_with_gemini(
    *,
    client: Any,
    model_name: str,
    user_msg: str,
    recent_history: Optional[List[Dict[str, str]]],
    today_local_str: str,
) -> Optional[Dict[str, Any]]:
    if client is None or types is None:
        return None

    history_lines = []
    for h in (recent_history or [])[-4:]:
        role = "Elder" if h.get("role") == "user" else "Assistant"
        history_lines.append(f"{role}: {h.get('text', '')}")
    history_block = "\n".join(history_lines) if history_lines else "None"

    system_inst = """You extract structured daily health diary records from an elderly person's Malayalam, English, or Manglish conversation.
STRICT RULES:
1. Extract ONLY values explicitly stated by the elder (or clearly confirmed in context). NEVER invent, guess, or default missing numbers to 0.
2. If a reading is ambiguous, uncertain ("maybe", "around", "I think", "high sugar" without a number, or single BP number like "BP 140" without diastolic), set "needs_clarification": true and leave the uncertain field null.
3. If the elder is correcting a previously reported value ("actually it was...", "not 140, 125/80", "അല്ല..."), set "is_correction": true.
4. For "date", return "YYYY-MM-DD" only if explicitly mentioned (or "yesterday"), otherwise return "today". Never invent a date.
5. Output STRICT JSON only with keys:
{
  "has_health_content": bool,
  "date": "today" or "YYYY-MM-DD",
  "is_correction": bool,
  "needs_clarification": bool,
  "clarification_reason": string or null,
  "confidence": float (0.0-1.0),
  "fields": {
    "bp_systolic": int or null,
    "bp_diastolic": int or null,
    "blood_sugar": float or null,
    "blood_sugar_context": "fasting" | "post_meal" | "random" | null,
    "water_intake_glasses": float or null,
    "water_intake_ml": int or null,
    "sleep_hours": float or null,
    "sleep_quality": "good" | "restless" | "poor" | null,
    "activity_steps": int or null,
    "activity_summary": string or null,
    "meal_info": string or null,
    "mood_rating": int (1-5) or null,
    "pain_level": int (0-10) or null,
    "notes": string or null
  }
}"""

    prompt = (
        f"Today's local date (Asia/Kolkata): {today_local_str}\n"
        f"Recent conversation:\n{history_block}\n\n"
        f"Latest elder message: \"{user_msg}\"\n"
        "Extract only explicitly stated health diary fields as strict JSON."
    )

    def _invoke():
        cfg_kwargs: Dict[str, Any] = {
            "system_instruction": system_inst,
            "temperature": 0.1,
            "max_output_tokens": 450,
            "response_mime_type": "application/json",
        }
        try:
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
        except Exception:
            pass
        try:
            cfg = types.GenerateContentConfig(**cfg_kwargs)
        except Exception:
            cfg = types.GenerateContentConfig(
                system_instruction=system_inst,
                temperature=0.1,
                max_output_tokens=450,
            )
        return client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=cfg,
        )

    try:
        resp = await asyncio.to_thread(_invoke)
        if resp and getattr(resp, "text", None):
            cleaned = resp.text.strip()
            match = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if match:
                cleaned = match.group(0)
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return parsed
    except Exception as exc:
        logger.debug("Gemini health diary extraction fallback triggered: %s", exc)
    return None


async def process_conversational_health_diary(
    *,
    db: Any,
    elder_id: str,
    user_msg: str,
    message_id: Optional[str] = None,
    recent_history: Optional[List[Dict[str, str]]] = None,
    llm_client: Any = None,
    model_name: str = "gemini-3.5-flash",
    now_dt: Optional[datetime] = None,
) -> DiaryExtractionOutcome:
    """
    End-to-end conversation Health Diary pipeline:
    1. Quick pre-filter for health cues
    2. Extract via existing Gemini client (with deterministic fallback)
    3. Validate values & date
    4. Ask for clarification if ambiguous (never store uncertain readings)
    5. Upsert duplicate-safely into CentralDatabase `health_diary`
    """
    if not user_msg or not user_msg.strip():
        return DiaryExtractionOutcome()

    if not has_health_diary_cue(user_msg, recent_history):
        return DiaryExtractionOutcome()

    now_local = (now_dt or datetime.now(timezone.utc)).astimezone(LOCAL_TZ)
    today_str = now_local.date().isoformat()

    raw_parsed = await _extract_with_gemini(
        client=llm_client,
        model_name=model_name,
        user_msg=user_msg.strip(),
        recent_history=recent_history,
        today_local_str=today_str,
    )
    if raw_parsed is None:
        raw_parsed = _deterministic_fallback_extract(user_msg, recent_history, now_local)

    has_content = bool(raw_parsed.get("has_health_content"))
    needs_clarification = bool(raw_parsed.get("needs_clarification"))
    clarification_reason = raw_parsed.get("clarification_reason")
    is_correction = bool(raw_parsed.get("is_correction"))
    confidence = raw_parsed.get("confidence")
    try:
        confidence = max(0.0, min(1.0, float(confidence))) if confidence is not None else None
    except (TypeError, ValueError):
        confidence = None

    target_date = resolve_target_date(raw_parsed.get("date"), now_local)
    validated_fields, val_reason = validate_extracted_fields(raw_parsed.get("fields") or {})

    if val_reason and not validated_fields:
        needs_clarification = True
        clarification_reason = clarification_reason or val_reason

    if needs_clarification or (has_content and not validated_fields and clarification_reason):
        return DiaryExtractionOutcome(
            has_health_content=True,
            target_date=target_date,
            validated_fields={},
            is_correction=is_correction,
            needs_clarification=True,
            clarification_prompt=_build_clarification_message(clarification_reason, user_msg),
            saved_status="skipped_uncertain",
            confidence=confidence,
        )

    if not validated_fields or not target_date:
        return DiaryExtractionOutcome(
            has_health_content=has_content,
            target_date=target_date,
            validated_fields={},
            saved_status="empty",
            confidence=confidence,
        )

    entry, status = db.upsert_conversational_health_diary(
        elder_id=elder_id,
        date_str=target_date,
        fields=validated_fields,
        source_message_id=message_id,
        confidence=confidence,
        is_correction=is_correction,
    )
    return DiaryExtractionOutcome(
        has_health_content=True,
        target_date=target_date,
        validated_fields=validated_fields,
        is_correction=is_correction,
        needs_clarification=False,
        saved_status=status,
        saved_entry_id=entry.id if entry else None,
        confidence=confidence,
    )
