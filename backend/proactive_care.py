"""
Personalized Proactive Check-ins Engine & API Router for ElderCare Copilot.

Reuses existing infrastructure:
- `interaction_sessions` and `chat_messages` in CentralDatabase (`backend/database/mongodb.py`)
- `care_checkins` persistence via `CareCheckinRecord`
- Medication schedule & Malayalam reminder generation (`backend/medications/router.py`)
- Personalized Kunchu system prompt, LLM client, and Malayalam TTS cache (`backend/main.py`)

Uses a deterministic, per-elder 30-minute slot frequency model (no ML / Random Forest).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Coroutine, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

try:
    from database.mongodb import CentralDatabase, get_central_db
    from database.schemas import (
        CareCheckinRecord,
        ChatMessageRecord,
        InteractionSession,
        MedicationReminderHistoryItem,
        MessageRole,
    )
    from medications.router import (
        generate_malayalam_reminder_text,
        is_time_due,
        parse_time_slot,
    )
except ImportError:
    from backend.database.mongodb import CentralDatabase, get_central_db
    from backend.database.schemas import (
        CareCheckinRecord,
        ChatMessageRecord,
        InteractionSession,
        MedicationReminderHistoryItem,
        MessageRole,
    )
    from backend.medications.router import (
        generate_malayalam_reminder_text,
        is_time_due,
        parse_time_slot,
    )

try:
    from google.genai import types
except ImportError:
    types = None

logger = logging.getLogger("proactive_care")

DEFAULT_LOCAL_TZ = timezone(timedelta(hours=5, minutes=30))  # Asia/Kolkata


def is_proactive_dev_mode() -> bool:
    """
    Returns True only in non-production development/test environments when dev
    testing is not explicitly disabled. Always False in production.
    """
    for var_name in ("APP_ENV", "ENVIRONMENT", "ENV"):
        val = (os.getenv(var_name) or "").strip().lower()
        if val in ("production", "prod"):
            return False

    explicit = os.getenv("PROACTIVE_DEV_TESTING_ENABLED")
    if explicit is not None:
        return explicit.strip().lower() in ("1", "true", "yes", "on")

    env = (os.getenv("APP_ENV") or os.getenv("ENVIRONMENT") or os.getenv("ENV") or "development").strip().lower()
    return env in ("development", "dev", "local", "test", "testing")


@dataclass
class ProactiveConfig:
    history_days: int = int(os.getenv("PROACTIVE_HISTORY_DAYS", "30"))
    min_history_sessions: int = int(os.getenv("PROACTIVE_MIN_HISTORY_SESSIONS", "5"))
    min_slot_count: int = int(os.getenv("PROACTIVE_MIN_SLOT_COUNT", "2"))
    max_usual_slots: int = int(os.getenv("PROACTIVE_MAX_USUAL_SLOTS", "3"))
    slot_minutes: int = 30
    grace_period_minutes: int = int(os.getenv("PROACTIVE_GRACE_PERIOD_MINUTES", "15"))
    trigger_window_minutes: int = int(os.getenv("PROACTIVE_TRIGGER_WINDOW_MINUTES", "60"))
    imminent_reminder_window_minutes: int = int(os.getenv("PROACTIVE_IMMINENT_REMINDER_MINUTES", "15"))
    reminder_due_grace_minutes: int = int(os.getenv("PROACTIVE_REMINDER_DUE_GRACE_MINUTES", "5"))
    reminder_wait_timeout_seconds: int = int(os.getenv("PROACTIVE_REMINDER_WAIT_TIMEOUT_SECONDS", "120"))
    quiet_hours_start: str = os.getenv("PROACTIVE_QUIET_HOURS_START", "22:00")
    quiet_hours_end: str = os.getenv("PROACTIVE_QUIET_HOURS_END", "07:00")
    max_checkins_per_day: int = int(os.getenv("PROACTIVE_MAX_CHECKINS_PER_DAY", "2"))
    cooldown_minutes: int = int(os.getenv("PROACTIVE_COOLDOWN_MINUTES", "180"))
    pattern_refresh_hours: int = int(os.getenv("PROACTIVE_PATTERN_REFRESH_HOURS", "24"))
    pattern_min_new_sessions: int = int(os.getenv("PROACTIVE_PATTERN_MIN_NEW_SESSIONS", "3"))
    active_session_ttl_minutes: int = int(os.getenv("PROACTIVE_ACTIVE_SESSION_TTL_MINUTES", "60"))
    check_interval_seconds: int = int(os.getenv("PROACTIVE_CHECK_INTERVAL_SECONDS", "60"))
    timezone_offset_minutes: int = int(os.getenv("PROACTIVE_TZ_OFFSET_MINUTES", "330"))

    @property
    def local_tz(self) -> timezone:
        return timezone(timedelta(minutes=self.timezone_offset_minutes))


@dataclass
class ElderPattern:
    elder_id: str
    usual_slots: List[int]
    slot_counts: Dict[int, int]
    insufficient_history: bool
    fallback_times: List[Tuple[int, int]]
    session_count: int
    computed_at: datetime


class ProactiveEvaluateResponse(BaseModel):
    checked_elders: int
    checkins_initiated: List[Dict[str, Any]] = []
    reminders_delivered: List[Dict[str, Any]] = []
    reminders_queued: List[Dict[str, Any]] = []


class ProactiveDevConfigRequest(BaseModel):
    grace_period_minutes: Optional[int] = None
    trigger_window_minutes: Optional[int] = None
    imminent_reminder_window_minutes: Optional[int] = None
    reminder_due_grace_minutes: Optional[int] = None
    reminder_wait_timeout_seconds: Optional[int] = None
    quiet_hours_start: Optional[str] = None
    quiet_hours_end: Optional[str] = None
    max_checkins_per_day: Optional[int] = None
    cooldown_minutes: Optional[int] = None
    active_session_ttl_minutes: Optional[int] = None
    check_interval_seconds: Optional[int] = None
    min_history_sessions: Optional[int] = None
    min_slot_count: Optional[int] = None
    max_usual_slots: Optional[int] = None
    simulated_time: Optional[str] = None
    clear_simulated_time: bool = False
    reset: bool = False


class ProactiveDevTriggerRequest(BaseModel):
    simulated_time: Optional[str] = None
    refresh_pattern: bool = True


def _slot_label(slot_index: int) -> str:
    hour = slot_index // 2
    minute = (slot_index % 2) * 30
    return f"{hour:02d}:{minute:02d}"


def _parse_hhmm(value: str) -> Optional[int]:
    parsed = parse_time_slot(value)
    if not parsed:
        return None
    return parsed[0] * 60 + parsed[1]


def _normalize_opening_for_dedup(text: str) -> str:
    return re.sub(r"[\s.,!?'\"]+", " ", (text or "").strip().lower()).strip()


def _fallback_openings_for_elder(gender: Optional[str], preferred_language: str) -> List[str]:
    if preferred_language == "en":
        return [
            "Hello! How are you doing today? I thought we could chat for a little while.",
            "How has your day been going so far? Would you like to talk for a few minutes?",
            "What are you up to right now? I am right here if you feel like talking.",
            "Just checking in on you! Are you feeling comfortable and doing well today?",
        ]

    g = (gender or "").strip().lower()
    if g == "male":
        sal = "അപ്പൂപ്പാ"
        return [
            f"സുഖമാണോ {sal}? ഇന്ന് കുറച്ച് നേരം സംസാരിക്കാമെന്ന് വിചാരിച്ചു.",
            f"ഇന്ന് ദിവസം എങ്ങനെയുണ്ടായിരുന്നു {sal}? എന്തൊക്കെയാണ് വിശേഷങ്ങൾ?",
            f"എന്തെടുക്കുകയാണ് {sal}? കുറച്ച് നേരം എന്നോട് സംസാരിക്കാമോ?",
            f"ഇന്ന് {sal}നോട് സംസാരിക്കാൻ വന്നതാണ്. സുഖമാണല്ലോ?",
        ]
    if g == "female":
        sal = "അമ്മൂമ്മേ"
        return [
            f"സുഖമാണോ {sal}? ഇന്ന് കുറച്ച് നേരം സംസാരിക്കാമെന്ന് വിചാരിച്ചു.",
            f"ഇന്ന് ദിവസം എങ്ങനെയുണ്ടായിരുന്നു {sal}? എന്തൊക്കെയാണ് വിശേഷങ്ങൾ?",
            f"എന്തെടുക്കുകയാണ് {sal}? കുറച്ച് നേരം എന്നോട് സംസാരിക്കാമോ?",
            f"ഇന്ന് {sal}യോട് സംസാരിക്കാൻ വന്നതാണ്. സുഖമാണല്ലോ?",
        ]
    return [
        "സുഖമാണോ? ഇന്ന് കുറച്ച് നേരം സംസാരിക്കാമെന്ന് വിചാരിച്ചു.",
        "ഇന്ന് ദിവസം എങ്ങനെയുണ്ടായിരുന്നു? എന്തൊക്കെയാണ് വിശേഷങ്ങൾ?",
        "എന്തെടുക്കുകയാണ്? കുറച്ച് നേരം സംസാരിക്കാമോ?",
        "ഇന്ന് നിങ്ങളോട് സംസാരിക്കാൻ വന്നതാണ്. സുഖമാണല്ലോ?",
    ]


class ProactiveCareEngine:
    """
    Coordinates per-elder frequency pattern learning, missed-period detection,
    natural Malayalam proactive conversation initiation, and medication reminder priority.
    """

    def __init__(
        self,
        config: Optional[ProactiveConfig] = None,
        db_provider: Optional[Callable[[], CentralDatabase]] = None,
    ):
        self.config = config or ProactiveConfig()
        self._default_config_snapshot = asdict(self.config)
        self._db_provider = db_provider or get_central_db
        self._pattern_cache: Dict[str, ElderPattern] = {}
        self._queued_reminders: Dict[str, List[Dict[str, Any]]] = {}
        self._in_flight_turns: set[str] = set()
        self._eval_lock = asyncio.Lock()
        self._simulated_now_utc: Optional[datetime] = None
        self._scheduler_wakeup_event: Optional[asyncio.Event] = None

        # Runtime hooks wired from main.py (with safe late fallback)
        self._llm_client_getter: Optional[Callable[[], Any]] = None
        self._model_name: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
        self._prompt_builder: Optional[Callable[[str], Tuple[str, str, str]]] = None
        self._reply_extractor: Optional[Callable[[Any], str]] = None
        self._dialogue_sanitizer: Optional[Callable[[str], str]] = None
        self._tts_generator: Optional[Callable[[str], Coroutine[Any, Any, bytes]]] = None
        self._tts_text_cache: Optional[Dict[str, str]] = None
        self._audio_data_cache: Optional[Dict[str, bytes]] = None

    def bind_runtime(
        self,
        *,
        llm_client_getter: Callable[[], Any],
        model_name: str,
        prompt_builder: Callable[[str], Tuple[str, str, str]],
        reply_extractor: Callable[[Any], str],
        dialogue_sanitizer: Callable[[str], str],
        tts_generator: Callable[[str], Coroutine[Any, Any, bytes]],
        tts_text_cache: Dict[str, str],
        audio_data_cache: Dict[str, bytes],
        db_provider: Optional[Callable[[], CentralDatabase]] = None,
    ) -> None:
        self._llm_client_getter = llm_client_getter
        self._model_name = model_name
        self._prompt_builder = prompt_builder
        self._reply_extractor = reply_extractor
        self._dialogue_sanitizer = dialogue_sanitizer
        self._tts_generator = tts_generator
        self._tts_text_cache = tts_text_cache
        self._audio_data_cache = audio_data_cache
        if db_provider is not None:
            self._db_provider = db_provider

    @property
    def db(self) -> CentralDatabase:
        return self._db_provider()

    def _ensure_runtime_bound(self) -> None:
        if self._prompt_builder is not None and self._tts_generator is not None:
            return
        try:
            import main as app_main
        except ImportError:
            try:
                from backend import main as app_main
            except ImportError:
                return

        self.bind_runtime(
            llm_client_getter=lambda: getattr(app_main, "client", None),
            model_name=getattr(app_main, "MODEL_NAME", self._model_name),
            prompt_builder=app_main._build_personalized_system_prompt,
            reply_extractor=app_main._extract_clean_reply_from_response,
            dialogue_sanitizer=app_main._sanitize_dialogue_text,
            tts_generator=app_main._generate_tts_audio,
            tts_text_cache=app_main.tts_text_cache,
            audio_data_cache=app_main.audio_data_cache,
            db_provider=lambda: app_main.get_central_db(),
        )

    def current_utc_now(self, now_dt: Optional[datetime] = None) -> datetime:
        """
        Returns the evaluation UTC timestamp. Honors dev-only simulated time ONLY
        when dev mode is active and `now_dt` was not explicitly provided.
        """
        if now_dt is not None:
            dt = now_dt
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=self.config.local_tz)
            return dt.astimezone(timezone.utc)
        if is_proactive_dev_mode() and self._simulated_now_utc is not None:
            return self._simulated_now_utc
        return datetime.now(timezone.utc)

    def set_simulated_now(self, simulated_dt: Optional[datetime]) -> Optional[datetime]:
        """Dev-only clock override. Disabled in production."""
        if not is_proactive_dev_mode():
            raise RuntimeError("Simulated time overrides are disabled in production.")
        if simulated_dt is None:
            self._simulated_now_utc = None
            return None
        dt = simulated_dt
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=self.config.local_tz)
        self._simulated_now_utc = dt.astimezone(timezone.utc)
        return self._simulated_now_utc

    def apply_dev_config(self, updates: Dict[str, Any], reset: bool = False) -> Dict[str, Any]:
        """Dev-only runtime config override for short intervals/grace periods on localhost."""
        if not is_proactive_dev_mode():
            raise RuntimeError("Development config overrides are disabled in production.")
        if reset:
            for k, v in self._default_config_snapshot.items():
                setattr(self.config, k, v)
            self._simulated_now_utc = None
            self._pattern_cache.clear()
        for key, val in updates.items():
            if val is None or not hasattr(self.config, key):
                continue
            if isinstance(val, int) and val < 0:
                raise ValueError(f"Config field '{key}' must be non-negative.")
            if key == "check_interval_seconds" and val < 1:
                raise ValueError("check_interval_seconds must be >= 1.")
            setattr(self.config, key, val)
        if "min_history_sessions" in updates or "min_slot_count" in updates or "max_usual_slots" in updates:
            self._pattern_cache.clear()
        if self._scheduler_wakeup_event is not None:
            self._scheduler_wakeup_event.set()
        return asdict(self.config)

    # ------------------------------------------------------------------
    # 1. FREQUENCY-BASED INTERACTION PATTERN LEARNING
    # ------------------------------------------------------------------

    def get_elder_pattern(
        self,
        elder_id: str,
        now_dt: Optional[datetime] = None,
        force_refresh: bool = False,
    ) -> ElderPattern:
        """
        Learns an individual elder's usual 30-minute interaction slots from
        `interaction_sessions` over the last 30 days, considering ONLY
        `user_initiated` sessions and excluding system-initiated sessions.
        Refreshes only periodically or when sufficient new sessions arrive.
        """
        now_utc = self.current_utc_now(now_dt)
        cutoff = now_utc - timedelta(days=self.config.history_days)
        sessions = self.db.get_user_initiated_sessions_since(elder_id, cutoff, now_utc)
        session_count = len(sessions)

        cached = self._pattern_cache.get(elder_id)
        if cached and not force_refresh:
            age_secs = (now_utc - cached.computed_at).total_seconds()
            new_sessions = session_count - cached.session_count
            if (
                age_secs < self.config.pattern_refresh_hours * 3600
                and new_sessions < self.config.pattern_min_new_sessions
                and new_sessions >= 0
            ):
                return cached

        local_tz = self.config.local_tz
        slot_counts: Counter[int] = Counter()
        for sess in sessions:
            st = CentralDatabase._parse_iso_dt(sess.start_time)
            if not st:
                continue
            local_st = st.astimezone(local_tz)
            slot_idx = local_st.hour * 2 + (1 if local_st.minute >= 30 else 0)
            slot_counts[slot_idx] += 1

        qualifying = [
            (slot_idx, cnt)
            for slot_idx, cnt in slot_counts.items()
            if cnt >= self.config.min_slot_count
        ]
        qualifying.sort(key=lambda item: (-item[1], item[0]))

        insufficient = (session_count < self.config.min_history_sessions) or (len(qualifying) == 0)
        usual_slots = [] if insufficient else [s for s, _ in qualifying[: self.config.max_usual_slots]]

        fallback_times: List[Tuple[int, int]] = []
        if insufficient:
            try:
                for r in self.db.get_reminders(elder_id):
                    if r.get("done"):
                        continue
                    r_type = str(r.get("type") or "").strip().lower()
                    if r_type not in ("wellness", "routine"):
                        continue
                    parsed = parse_time_slot(str(r.get("time") or ""))
                    if parsed and parsed not in fallback_times:
                        fallback_times.append(parsed)
            except Exception:
                fallback_times = []

        pattern = ElderPattern(
            elder_id=elder_id,
            usual_slots=usual_slots,
            slot_counts=dict(slot_counts),
            insufficient_history=insufficient,
            fallback_times=fallback_times,
            session_count=session_count,
            computed_at=now_utc,
        )
        self._pattern_cache[elder_id] = pattern
        return pattern

    # ------------------------------------------------------------------
    # 2. SAFEGUARDS & MEDICATION PRIORITY
    # ------------------------------------------------------------------

    def is_quiet_hours(self, now_local: datetime) -> bool:
        start_min = _parse_hhmm(self.config.quiet_hours_start)
        end_min = _parse_hhmm(self.config.quiet_hours_end)
        if start_min is None or end_min is None or start_min == end_min:
            return False
        curr_min = now_local.hour * 60 + now_local.minute
        if start_min < end_min:
            return start_min <= curr_min < end_min
        return curr_min >= start_min or curr_min < end_min

    def _today_reminder_id(self, elder_id: str, now_local: datetime, time_str: str) -> str:
        date_compact = now_local.strftime("%Y%m%d")
        time_slug = time_str.strip().replace(" ", "_")
        return f"rem_{elder_id}_{date_compact}_{time_slug}"

    def _is_reminder_already_handled_today(
        self,
        elder_id: str,
        now_local: datetime,
        scheduled_time: str,
        medication_ids: List[str],
    ) -> Tuple[bool, Optional[MedicationReminderHistoryItem]]:
        """
        Checks `medication_reminder_history` to see if today's reminder for this
        time slot was already delivered or acknowledged.
        """
        expected_id = self._today_reminder_id(elder_id, now_local, scheduled_time)
        today_str = now_local.strftime("%Y-%m-%d")

        existing = self.db.get_reminder_history_by_id(expected_id)
        if existing:
            if existing.delivery_status == "delivered" or existing.adherence_status != "not_acknowledged":
                return True, existing
            return False, existing

        history = self.db.get_reminder_history(elder_id, limit=30)
        for item in history:
            if item.medication_id not in medication_ids:
                continue
            item_dt = CentralDatabase._parse_iso_dt(item.scheduled_datetime)
            item_local_date = item_dt.astimezone(self.config.local_tz).strftime("%Y-%m-%d") if item_dt else item.scheduled_datetime[:10]
            if item_local_date != today_str:
                continue
            if item.delivery_status == "delivered" or item.adherence_status != "not_acknowledged":
                return True, item

        for log in self.db.get_medication_logs(elder_id, limit=30):
            if log.medicine_id not in medication_ids:
                continue
            log_dt = CentralDatabase._parse_iso_dt(log.timestamp)
            log_local_date = log_dt.astimezone(self.config.local_tz).strftime("%Y-%m-%d") if log_dt else log.timestamp[:10]
            if log_local_date == today_str and log.taken_status in ("taken", "skipped", "not_taken", "postponed", "snoozed"):
                return True, None
        return False, None

    def get_due_unacknowledged_medication_groups(
        self,
        elder_id: str,
        now_dt: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Reuses `parse_time_slot` and `is_time_due` from medications.router to find
        due medication groups for `elder_id` that have not yet been delivered/acknowledged today.
        """
        now_utc = self.current_utc_now(now_dt)
        now_local = now_utc.astimezone(self.config.local_tz)
        meds = self.db.get_medicines(elder_id)

        due_by_time: Dict[str, List[Dict[str, Any]]] = {}
        for m in meds:
            if not m.is_active:
                continue
            for s in m.schedules:
                time_val = (
                    getattr(s, "time_of_day", None)
                    or getattr(s, "time", None)
                    or (s.get("time") or s.get("time_of_day") if isinstance(s, dict) else None)
                )
                if not time_val:
                    continue
                if is_time_due(time_val, now_local.hour, now_local.minute, grace_minutes=self.config.reminder_due_grace_minutes):
                    due_by_time.setdefault(time_val, []).append({
                        "medication_id": m.id,
                        "medicine_name": m.name,
                        "name": m.name,
                        "dosage": m.dosage,
                        "scheduled_time": time_val,
                        "instructions": m.instructions,
                    })

        groups: List[Dict[str, Any]] = []
        for time_val, med_list in due_by_time.items():
            med_ids = [item["medication_id"] for item in med_list]
            handled, existing = self._is_reminder_already_handled_today(elder_id, now_local, time_val, med_ids)
            if handled:
                continue
            parsed = parse_time_slot(time_val)
            minutes_overdue = 0
            if parsed:
                sched_min = parsed[0] * 60 + parsed[1]
                curr_min = now_local.hour * 60 + now_local.minute
                minutes_overdue = (curr_min - sched_min + 1440) % 1440

            reminder_id = existing.reminder_id if existing else self._today_reminder_id(elder_id, now_local, time_val)
            groups.append({
                "reminder_id": reminder_id,
                "scheduled_time": time_val,
                "medicines": med_list,
                "minutes_overdue": minutes_overdue,
                "existing": existing,
            })
        return groups

    def has_imminent_or_active_medication_reminder(
        self,
        elder_id: str,
        now_dt: Optional[datetime] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Returns (True, reason) if a medication reminder is:
        - currently due (and not yet acknowledged/handled today), OR
        - approaching within `imminent_reminder_window_minutes`, OR
        - recently delivered and still awaiting elder acknowledgement within the window.
        """
        now_utc = self.current_utc_now(now_dt)
        now_local = now_utc.astimezone(self.config.local_tz)
        curr_min = now_local.hour * 60 + now_local.minute

        # 1. Check any unacknowledged delivered reminder within recent window
        for item in self.db.get_reminder_history(elder_id, limit=5):
            if item.adherence_status == "not_acknowledged":
                ref_dt = (
                    CentralDatabase._parse_iso_dt(item.notification_delivered_at)
                    or CentralDatabase._parse_iso_dt(item.scheduled_datetime)
                )
                if ref_dt:
                    age_min = (now_utc - ref_dt).total_seconds() / 60.0
                    if -self.config.imminent_reminder_window_minutes <= age_min <= self.config.imminent_reminder_window_minutes:
                        return True, f"pending_reminder:{item.medicine_name}"

        # 2. Check upcoming or due active medications
        meds = self.db.get_medicines(elder_id)
        for m in meds:
            if not m.is_active:
                continue
            for s in m.schedules:
                time_val = (
                    getattr(s, "time_of_day", None)
                    or getattr(s, "time", None)
                    or (s.get("time") or s.get("time_of_day") if isinstance(s, dict) else None)
                )
                if not time_val:
                    continue
                parsed = parse_time_slot(time_val)
                if not parsed:
                    continue
                sched_min = parsed[0] * 60 + parsed[1]

                # Due now (0..due_grace past) or upcoming within imminent window
                diff_past = (curr_min - sched_min + 1440) % 1440
                diff_until = (sched_min - curr_min + 1440) % 1440
                is_due_now = 0 <= diff_past <= self.config.reminder_due_grace_minutes
                is_approaching = 0 <= diff_until <= self.config.imminent_reminder_window_minutes

                if is_due_now or is_approaching:
                    handled, _ = self._is_reminder_already_handled_today(elder_id, now_local, time_val, [m.id])
                    if not handled:
                        return True, f"imminent_medication:{m.name}@{time_val}"

        return False, None

    # ------------------------------------------------------------------
    # 3. NATURAL MALAYALAM OPENING & TTS GENERATION
    # ------------------------------------------------------------------

    def _elder_salutation(self, elder_id: str) -> Tuple[str, Optional[str], str]:
        elder = self.db.get_elder_by_id(elder_id)
        if not elder:
            return "പ്രിയപ്പെട്ടവരേ", None, "ml"
        g = (elder.gender or "").strip().lower()
        lang = elder.preferred_language.value if hasattr(elder.preferred_language, "value") else str(elder.preferred_language or "ml")
        if g == "male":
            sal = "അപ്പൂപ്പാ"
        elif g == "female":
            sal = "അമ്മൂമ്മേ"
        else:
            sal = "പ്രിയപ്പെട്ടവരേ"
        return sal, elder.gender, lang

    async def _synthesize_and_cache_tts(self, text: str) -> Optional[str]:
        self._ensure_runtime_bound()
        if not text:
            return None
        audio_id = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        if self._tts_text_cache is not None:
            self._tts_text_cache[audio_id] = text
            if len(self._tts_text_cache) > 400:
                self._tts_text_cache.pop(next(iter(self._tts_text_cache)), None)

        if self._tts_generator is not None:
            try:
                audio_bytes = await self._tts_generator(text)
                if audio_bytes and self._audio_data_cache is not None:
                    self._audio_data_cache[audio_id] = audio_bytes
                    if len(self._audio_data_cache) > 400:
                        self._audio_data_cache.pop(next(iter(self._audio_data_cache)), None)
            except Exception as err:
                logger.warning("Proactive TTS pre-synthesis warning: %s", err)
        return f"/api/tts/stream/{audio_id}"

    async def generate_opening_message(
        self,
        elder_id: str,
        now_local: datetime,
    ) -> str:
        """
        Uses the existing personalized Kunchu prompt + LLM client + recent context
        to generate a warm, varied Malayalam opening question without repeating recent ones.
        """
        self._ensure_runtime_bound()
        _, gender, lang = self._elder_salutation(elder_id)
        recent_checkins = self.db.get_care_checkins(elder_id, limit=5)
        recent_openings = [c.prompt_text for c in recent_checkins if c.prompt_text]
        recent_norm = {_normalize_opening_for_dedup(p) for p in recent_openings}

        # Gather safe brief conversation context
        recent_msgs = self.db.get_chat_history(elder_id, limit=4)
        context_lines = [
            f"{'Elder' if m.role == MessageRole.USER else 'Kunchu'}: {m.text}"
            for m in recent_msgs
            if m.text
        ]
        context_block = "\n".join(context_lines) if context_lines else "No recent messages."

        # Consult Health Diary for today's missing fields so we ask only what is still unrecorded
        today_str = now_local.date().isoformat()
        try:
            missing_diary = self.db.get_missing_daily_diary_fields(elder_id, today_str)
        except Exception:
            missing_diary = []

        topic_descriptions = {
            "sleep": "how well they slept last night or how many hours they rested",
            "water_intake": "whether they have had enough glasses of water today",
            "meals": "what they had to eat today",
            "blood_pressure": "if they happened to check their blood pressure today",
            "blood_sugar": "if they checked their blood sugar today",
            "physical_activity": "whether they went for a short walk or did light movement today",
        }
        topic_keywords = {
            "sleep": ("ഉറക്ക", "ഉറങ്ങി", "sleep", "rested"),
            "water_intake": ("വെള്ളം", "ഗ്ലാസ്", "water", "hydrated"),
            "meals": ("ഭക്ഷണം", "കഴിച്ച", "breakfast", "lunch", "dinner", "eat", "meal"),
            "blood_pressure": ("ബിപി", "പ്രഷർ", "blood pressure", "bp"),
            "blood_sugar": ("ഷുഗർ", "blood sugar", "glucose"),
            "physical_activity": ("നടന്ന", "വ്യായാമ", "walk", "exercise", "steps"),
        }

        chosen_topic = None
        for field_key in missing_diary:
            kws = topic_keywords.get(field_key, ())
            already_asked_recently = any(
                any(kw in prev.lower() for kw in kws)
                for prev in recent_openings[:3]
            )
            if not already_asked_recently:
                chosen_topic = field_key
                break
        if chosen_topic is None and missing_diary:
            chosen_topic = missing_diary[0]

        diary_guidance = (
            f"- Gently weave in ONE friendly question about {topic_descriptions[chosen_topic]} (do not interrogate or ask multiple health questions at once).\n"
            if chosen_topic and chosen_topic in topic_descriptions
            else "- Gently ask how they are doing, what they are doing, or if they would like to chat for a bit.\n"
        )

        hour = now_local.hour
        if hour < 12:
            tod = "morning (രാവിലെ)"
        elif hour < 16:
            tod = "afternoon (ഉച്ചയ്ക്ക്)"
        elif hour < 20:
            tod = "evening (വൈകുന്നേരം)"
        else:
            tod = "night (രാത്രി)"

        avoid_block = (
            "\n".join(f"- {p}" for p in recent_openings)
            if recent_openings
            else "None yet."
        )

        prompt = (
            "You are initiating a gentle, friendly proactive check-in conversation with the elder because their usual chat time passed.\n"
            f"Current time of day: {tod}.\n"
            f"Recent conversation context:\n{context_block}\n\n"
            f"Previously used opening messages (DO NOT repeat or closely paraphrase these):\n{avoid_block}\n\n"
            "Instructions:\n"
            "- Write 1 or 2 short, warm, conversational sentences in natural Malayalam (or English ONLY if their profile explicitly specifies English).\n"
            f"{diary_guidance}"
            "- Do NOT mention missed schedules, monitoring, or medical advice.\n"
            "- Output ONLY the spoken message with no markdown, asterisks, or emojis."
        )

        llm_client = self._llm_client_getter() if self._llm_client_getter else None
        if llm_client is not None and self._prompt_builder is not None and types is not None:
            sys_prompt, _, _ = self._prompt_builder(elder_id)
            try:
                def _call_llm():
                    return llm_client.models.generate_content(
                        model=self._model_name,
                        contents=[prompt],
                        config=types.GenerateContentConfig(
                            system_instruction=sys_prompt,
                            temperature=0.85,
                            max_output_tokens=200,
                        ),
                    )

                response = await asyncio.to_thread(_call_llm)
                if response is not None:
                    extracted = (
                        self._reply_extractor(response)
                        if self._reply_extractor
                        else getattr(response, "text", "") or ""
                    )
                    if self._dialogue_sanitizer:
                        extracted = self._dialogue_sanitizer(extracted)
                    if extracted and _normalize_opening_for_dedup(extracted) not in recent_norm:
                        return extracted
            except Exception as exc:
                logger.warning("LLM proactive opening fallback for %s: %s", elder_id, exc)

        # Varied deterministic fallback that avoids repeating recent openings
        pool = _fallback_openings_for_elder(gender, lang)
        for candidate in pool:
            if _normalize_opening_for_dedup(candidate) not in recent_norm:
                return candidate
        return pool[len(recent_checkins) % len(pool)]

    # ------------------------------------------------------------------
    # 4. MISSED-PERIOD EVALUATION & CHECK-IN INITIATION
    # ------------------------------------------------------------------

    def _find_missed_period(
        self,
        elder_id: str,
        now_utc: datetime,
    ) -> Optional[Tuple[str, Optional[int], str, datetime]]:
        """
        Returns (period_key, slot_index_or_none, checkin_type, scheduled_for_dt)
        for the first missed usual period (or fallback scheduled check-in) whose
        grace period has elapsed and during which the elder has not interacted.
        """
        local_tz = self.config.local_tz
        now_local = now_utc.astimezone(local_tz)
        today = now_local.date()
        today_str = today.isoformat()

        pattern = self.get_elder_pattern(elder_id, now_utc)
        existing_keys = {
            c.period_key
            for c in self.db.get_care_checkins(elder_id, limit=30)
            if c.period_key
        }

        if not pattern.insufficient_history and pattern.usual_slots:
            for slot_idx in pattern.usual_slots:
                hour = slot_idx // 2
                minute = (slot_idx % 2) * 30
                p_start = datetime(today.year, today.month, today.day, hour, minute, tzinfo=local_tz)
                p_end = p_start + timedelta(minutes=self.config.slot_minutes)
                trigger_at = p_end + timedelta(minutes=self.config.grace_period_minutes)
                deadline = trigger_at + timedelta(minutes=self.config.trigger_window_minutes)

                if not (trigger_at <= now_local <= deadline):
                    continue

                period_key = f"{elder_id}:{today_str}:slot_{slot_idx}"
                if period_key in existing_keys:
                    continue

                if self.db.has_elder_interacted_in_window(elder_id, p_start, now_local):
                    continue

                return period_key, slot_idx, "personalized_checkin", p_start

        elif pattern.insufficient_history and pattern.fallback_times:
            for hour, minute in pattern.fallback_times:
                p_start = datetime(today.year, today.month, today.day, hour, minute, tzinfo=local_tz)
                trigger_at = p_start + timedelta(minutes=self.config.grace_period_minutes)
                deadline = trigger_at + timedelta(minutes=self.config.trigger_window_minutes)

                if not (trigger_at <= now_local <= deadline):
                    continue

                period_key = f"{elder_id}:{today_str}:fallback_{hour:02d}{minute:02d}"
                if period_key in existing_keys:
                    continue

                if self.db.has_elder_interacted_in_window(elder_id, p_start, now_local):
                    continue

                return period_key, None, "routine", p_start

        return None

    async def evaluate_elder_checkin(
        self,
        elder_id: str,
        now_dt: Optional[datetime] = None,
        diagnostics: Optional[Dict[str, Any]] = None,
    ) -> Optional[CareCheckinRecord]:
        """
        Evaluates safeguards, medication priority, and missed periods for one elder.
        If appropriate, initiates a real proactive Malayalam conversation.
        """
        now_utc = self.current_utc_now(now_dt)
        now_local = now_utc.astimezone(self.config.local_tz)
        today_str = now_local.date().isoformat()

        def _record_diag(status_str: str, reason_str: str, **extra: Any) -> None:
            if diagnostics is not None:
                diagnostics["status"] = status_str
                diagnostics["reason"] = reason_str
                if extra:
                    diagnostics["details"] = extra

        # Safeguard 1: Quiet hours
        if self.is_quiet_hours(now_local):
            _record_diag("suppressed", "quiet_hours", local_time=now_local.isoformat())
            return None

        # Safeguard 2: Do not send another check-in if previous one is unanswered
        unanswered_chk = self.db.get_unanswered_care_checkin(elder_id)
        if unanswered_chk is not None:
            _record_diag("suppressed", "unanswered_checkin", checkin_id=unanswered_chk.id)
            return None

        # Safeguard 3: Never interrupt an active conversation
        if elder_id in self._in_flight_turns:
            _record_diag("suppressed", "in_flight_turn")
            return None
        active_sess = self.db.get_recent_active_session(elder_id, now_utc, self.config.active_session_ttl_minutes)
        if active_sess is not None:
            _record_diag("suppressed", "active_conversation", session_id=active_sess.session_id)
            return None

        # Safeguard 4 & 5: Daily limit and cooldown between check-ins
        recent_checkins = self.db.get_care_checkins(elder_id, limit=50)
        today_count = 0
        for c in recent_checkins:
            c_dt = CentralDatabase._parse_iso_dt(c.initiated_at or c.scheduled_for)
            if c_dt and c_dt.astimezone(self.config.local_tz).date().isoformat() == today_str:
                today_count += 1
        if today_count >= self.config.max_checkins_per_day:
            _record_diag("suppressed", "daily_limit", today_count=today_count, max_checkins_per_day=self.config.max_checkins_per_day)
            return None

        if recent_checkins:
            last_dt = CentralDatabase._parse_iso_dt(recent_checkins[0].initiated_at or recent_checkins[0].scheduled_for)
            if last_dt:
                elapsed_min = (now_utc - last_dt).total_seconds() / 60.0
                if 0 <= elapsed_min < self.config.cooldown_minutes:
                    _record_diag("suppressed", "cooldown", elapsed_minutes=round(elapsed_min, 2), cooldown_minutes=self.config.cooldown_minutes)
                    return None

        # Safeguard 6: Medication reminder priority before starting check-in
        med_blocking, reason = self.has_imminent_or_active_medication_reminder(elder_id, now_utc)
        if med_blocking:
            logger.debug("Suppressing proactive check-in for %s (%s)", elder_id, reason)
            _record_diag("suppressed", "medication_priority", detail=reason)
            return None

        # Missed period check
        missed = self._find_missed_period(elder_id, now_utc)
        if not missed:
            pat = self.get_elder_pattern(elder_id, now_utc)
            _record_diag(
                "skipped",
                "insufficient_history" if (pat.insufficient_history and not pat.fallback_times) else "no_missed_period",
                insufficient_history=pat.insufficient_history,
                session_count=pat.session_count,
                usual_slots=[_slot_label(s) for s in pat.usual_slots],
                fallback_times=[f"{h:02d}:{m:02d}" for h, m in pat.fallback_times],
            )
            return None
        period_key, slot_idx, checkin_type, scheduled_for_dt = missed

        # Generate natural Malayalam opening & TTS audio
        opening_text = await self.generate_opening_message(elder_id, now_local)
        audio_url = await self._synthesize_and_cache_tts(opening_text)
        now_iso = now_utc.isoformat()
        checkin_id = f"chk_{elder_id}_{int(now_utc.timestamp() * 1000)}_{uuid.uuid4().hex[:6]}"
        session_id = f"proactive_{elder_id}_{now_local.strftime('%Y%m%d')}_{slot_idx if slot_idx is not None else 'fb'}_{uuid.uuid4().hex[:6]}"

        record = CareCheckinRecord(
            id=checkin_id,
            elder_id=elder_id,
            session_id=session_id,
            checkin_type=checkin_type,
            period_key=period_key,
            slot_index=slot_idx,
            prompt_text=opening_text,
            audio_url=audio_url,
            elder_response=None,
            status="awaiting_response",
            scheduled_for=scheduled_for_dt.astimezone(timezone.utc).isoformat(),
            initiated_at=now_iso,
            delivered_to_client=False,
            exchange_count=0,
            completed_at=None,
        )

        # Atomic duplicate-safe insert before creating session/message
        created = self.db.create_care_checkin_atomic(record)
        if created is None:
            if diagnostics is not None:
                diagnostics["status"] = "suppressed"
                diagnostics["reason"] = "duplicate_or_unanswered_atomic"
                diagnostics["details"] = {"period_key": period_key}
            return None

        if diagnostics is not None:
            diagnostics["status"] = "initiated"
            diagnostics["reason"] = "missed_period_triggered"
            diagnostics["details"] = {
                "period_key": period_key,
                "checkin_type": checkin_type,
                "slot_label": _slot_label(slot_idx) if slot_idx is not None else None,
            }

        # Initiate the actual conversation session & opening bot message
        self.db.start_interaction_session(
            elder_id=elder_id,
            session_id=session_id,
            start_time=now_iso,
            interaction_type="system_initiated",
            interaction_source="proactive_checkin",
        )
        msg_id = f"msg_{elder_id}_{int(now_utc.timestamp() * 1000)}_{uuid.uuid4().hex[:4]}_a"
        self.db.save_chat_message(
            ChatMessageRecord(
                id=msg_id,
                elder_id=elder_id,
                session_id=session_id,
                role=MessageRole.ASSISTANT,
                text=opening_text,
                audio_url=audio_url,
                timestamp=now_iso,
                metadata={
                    "interaction_type": "system_initiated",
                    "interaction_source": "proactive_checkin",
                    "checkin_id": checkin_id,
                    "period_key": period_key,
                },
            )
        )
        return created

    # ------------------------------------------------------------------
    # 5. MEDICATION REMINDER PRIORITY & CONVERSATION QUEUE
    # ------------------------------------------------------------------

    def _register_pending_reminder_record(
        self,
        elder_id: str,
        group: Dict[str, Any],
        now_utc: datetime,
        delivery_status: str = "pending",
    ) -> MedicationReminderHistoryItem:
        existing: Optional[MedicationReminderHistoryItem] = group.get("existing")
        salutation, _, _ = self._elder_salutation(elder_id)
        meds = group["medicines"]
        if existing and existing.reminder_message:
            rem_msg = existing.reminder_message
        else:
            rem_msg = generate_malayalam_reminder_text(
                medicine_name=meds[0]["medicine_name"],
                dosage=meds[0]["dosage"],
                scheduled_time=group["scheduled_time"],
                elder_salutation=salutation,
                medicines=meds if len(meds) > 1 else None,
            )

        now_iso = now_utc.isoformat()
        med_ids_str = ", ".join(m["medication_id"] for m in meds)
        med_names_str = ", ".join(m["medicine_name"] for m in meds)
        dosages_str = ", ".join(m["dosage"] for m in meds if m.get("dosage"))

        item = MedicationReminderHistoryItem(
            reminder_id=group["reminder_id"],
            user_id=elder_id,
            medication_id=meds[0]["medication_id"] if len(meds) == 1 else med_ids_str,
            medicine_name=med_names_str,
            dosage=dosages_str,
            scheduled_datetime=existing.scheduled_datetime if existing else now_iso,
            notification_delivered_at=now_iso if delivery_status == "delivered" else None,
            acknowledged_at=None,
            reminder_message=rem_msg,
            delivery_status=delivery_status,
            adherence_status="not_acknowledged",
            created_at=existing.created_at if existing else now_iso,
            updated_at=now_iso,
        )
        self.db.save_reminder_history(item)
        return item

    def _queue_reminder_for_boundary(self, elder_id: str, item: MedicationReminderHistoryItem, group: Dict[str, Any]) -> None:
        q = self._queued_reminders.setdefault(elder_id, [])
        if any(entry["reminder_id"] == item.reminder_id for entry in q):
            return
        q.append({
            "reminder_id": item.reminder_id,
            "scheduled_time": group["scheduled_time"],
            "medicine_name": item.medicine_name,
            "dosage": item.dosage,
            "reminder_message": item.reminder_message,
            "medicines": group["medicines"],
            "queued_at": datetime.now(timezone.utc),
        })

    async def _deliver_reminder_into_conversation(
        self,
        elder_id: str,
        session_id: Optional[str],
        item: MedicationReminderHistoryItem,
        now_utc: datetime,
    ) -> Dict[str, Any]:
        """
        Delivers a medication reminder as a bot message in `chat_messages`
        (preserving the existing `session_id` if one is active, or creating a
        `system_initiated` / `proactive_reminder` session if none is active)
        and marks `delivery_status='delivered'` in `medication_reminder_history`.
        """
        now_iso = now_utc.isoformat()
        target_session_id = session_id
        if not target_session_id:
            target_session_id = f"reminder_{elder_id}_{now_utc.strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:6]}"
            self.db.start_interaction_session(
                elder_id=elder_id,
                session_id=target_session_id,
                start_time=now_iso,
                interaction_type="system_initiated",
                interaction_source="proactive_reminder",
            )

        audio_url = await self._synthesize_and_cache_tts(item.reminder_message)
        msg_id = f"msg_{elder_id}_{int(now_utc.timestamp() * 1000)}_{uuid.uuid4().hex[:4]}_r"
        self.db.save_chat_message(
            ChatMessageRecord(
                id=msg_id,
                elder_id=elder_id,
                session_id=target_session_id,
                role=MessageRole.ASSISTANT,
                text=item.reminder_message,
                audio_url=audio_url,
                timestamp=now_iso,
                metadata={
                    "interaction_type": "system_initiated",
                    "interaction_source": "proactive_reminder",
                    "reminder_id": item.reminder_id,
                },
            )
        )
        self.db.update_reminder_delivery_status(
            item.reminder_id,
            delivery_status="delivered",
            delivered_at=now_iso,
        )
        return {
            "type": "medication_reminder",
            "reminder_id": item.reminder_id,
            "session_id": target_session_id,
            "message_id": msg_id,
            "text": item.reminder_message,
            "medicine_name": item.medicine_name,
            "dosage": item.dosage,
            "audio_url": audio_url,
            "timestamp": now_iso,
        }

    async def evaluate_due_medications_for_elder(
        self,
        elder_id: str,
        now_dt: Optional[datetime] = None,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Evaluates due medication reminders for `elder_id`.
        - If a proactive check-in just started (`awaiting_response`, `exchange_count == 0`)
          and is still within `reminder_wait_timeout_seconds` & due window, queues the
          reminder so the 1st exchange completes first.
        - Otherwise (timeout expired or no pending 1st exchange), delivers immediately
          without indefinite delay.
        Returns (delivered_list, queued_list).
        """
        now_utc = self.current_utc_now(now_dt)
        groups = self.get_due_unacknowledged_medication_groups(elder_id, now_utc)
        if not groups:
            return [], []

        delivered: List[Dict[str, Any]] = []
        queued: List[Dict[str, Any]] = []

        unanswered = self.db.get_unanswered_care_checkin(elder_id)
        active_sess = self.db.get_recent_active_session(elder_id, now_utc, self.config.active_session_ttl_minutes)
        in_flight = elder_id in self._in_flight_turns

        for g in groups:
            should_queue_for_exchange = False
            if in_flight:
                should_queue_for_exchange = True
            elif unanswered is not None and unanswered.exchange_count == 0:
                init_dt = CentralDatabase._parse_iso_dt(unanswered.initiated_at or unanswered.scheduled_for)
                elapsed_secs = (now_utc - init_dt).total_seconds() if init_dt else self.config.reminder_wait_timeout_seconds + 1
                near_window_end = g["minutes_overdue"] >= max(1, self.config.reminder_due_grace_minutes - 1)
                if 0 <= elapsed_secs < self.config.reminder_wait_timeout_seconds and not near_window_end:
                    should_queue_for_exchange = True

            if should_queue_for_exchange:
                item = self._register_pending_reminder_record(elder_id, g, now_utc, delivery_status="pending")
                self._queue_reminder_for_boundary(elder_id, item, g)
                queued.append({
                    "reminder_id": item.reminder_id,
                    "medicine_name": item.medicine_name,
                    "scheduled_time": g["scheduled_time"],
                })
            else:
                # Deliver now (either timeout elapsed, or no active check-in awaiting 1st response)
                if unanswered is not None:
                    self.db.update_care_checkin(
                        unanswered.id,
                        status="superseded",
                        completed_at=now_utc.isoformat(),
                    )
                target_session_id = (
                    unanswered.session_id
                    if unanswered and unanswered.session_id
                    else (active_sess.session_id if active_sess else None)
                )
                item = self._register_pending_reminder_record(elder_id, g, now_utc, delivery_status="delivered")
                payload = await self._deliver_reminder_into_conversation(elder_id, target_session_id, item, now_utc)
                self._queued_reminders[elder_id] = [
                    q for q in self._queued_reminders.get(elder_id, [])
                    if q["reminder_id"] != item.reminder_id
                ]
                delivered.append(payload)

        return delivered, queued

    # ------------------------------------------------------------------
    # 6. /CHAT CONVERSATION BOUNDARY HOOKS
    # ------------------------------------------------------------------

    def prepare_chat_context(
        self,
        elder_id: str,
        session_id: str,
        client_history: Optional[List[Any]],
    ) -> Tuple[List[Dict[str, str]], Optional[str]]:
        """
        Called at the start of `/chat`.
        - Marks turn in-flight so scheduler queues reminders until safe boundary.
        - Preserves conversation context by injecting DB messages from `session_id`
          (or an active awaiting_response proactive check-in session) when the
          client's `history` does not already include them.
        Returns (merged_history_dicts, active_checkin_id).
        """
        self._in_flight_turns.add(elder_id)
        existing_history = [
            {
                "role": h["role"] if isinstance(h, dict) else getattr(h, "role", "user"),
                "text": h["text"] if isinstance(h, dict) else getattr(h, "text", ""),
            }
            for h in (client_history or [])
        ]

        unanswered = self.db.get_unanswered_care_checkin(elder_id)
        active_checkin_id = unanswered.id if unanswered else None

        # Check DB history for current session (and any unanswered proactive session)
        db_msgs = self.db.get_session_messages(elder_id, session_id, limit=20)
        if unanswered and unanswered.session_id and unanswered.session_id != session_id:
            proactive_msgs = self.db.get_session_messages(elder_id, unanswered.session_id, limit=10)
            if proactive_msgs:
                seen_ids = {m.id for m in db_msgs}
                db_msgs = [m for m in proactive_msgs if m.id not in seen_ids] + db_msgs

        if not db_msgs:
            return existing_history, active_checkin_id

        existing_texts = {m["text"].strip() for m in existing_history if m.get("text")}
        prepended: List[Dict[str, str]] = []
        for dm in db_msgs:
            if dm.text.strip() in existing_texts:
                continue
            role_str = "user" if dm.role == MessageRole.USER else "model"
            prepended.append({"role": role_str, "text": dm.text})

        return prepended + existing_history, active_checkin_id

    async def finalize_chat_turn(
        self,
        elder_id: str,
        session_id: str,
        user_msg: str,
        active_checkin_id: Optional[str] = None,
        now_dt: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Called after `/chat` generates and persists the bot's reply.
        1. Marks any active `awaiting_response` check-in as responded/completed.
        2. Delivers any queued or due medication reminder as the next bot message
           in the SAME `session_id`, preserving conversation continuity.
        """
        now_utc = self.current_utc_now(now_dt)
        try:
            unanswered = self.db.get_unanswered_care_checkin(elder_id)
            target_chk_id = active_checkin_id or (unanswered.id if unanswered else None)
            if target_chk_id:
                prev_count = unanswered.exchange_count if unanswered and unanswered.id == target_chk_id else 0
                self.db.update_care_checkin(
                    target_chk_id,
                    status="completed",
                    elder_response=user_msg,
                    completed_at=now_utc.isoformat(),
                    delivered_to_client=True,
                    exchange_count=prev_count + 1,
                )

            follow_ups: List[Dict[str, Any]] = []
            # 1. Drain in-memory queued reminders for this elder
            queued_list = list(self._queued_reminders.pop(elder_id, []))
            seen_ids: set[str] = set()
            for q in queued_list:
                rem_item = self.db.get_reminder_history_by_id(q["reminder_id"])
                if not rem_item:
                    rem_item = MedicationReminderHistoryItem(
                        reminder_id=q["reminder_id"],
                        user_id=elder_id,
                        medication_id=q["medicines"][0]["medication_id"] if q.get("medicines") else "unknown",
                        medicine_name=q["medicine_name"],
                        dosage=q.get("dosage", ""),
                        scheduled_datetime=now_utc.isoformat(),
                        reminder_message=q["reminder_message"],
                        delivery_status="pending",
                        adherence_status="not_acknowledged",
                    )
                    self.db.save_reminder_history(rem_item)
                if rem_item.delivery_status == "delivered" or rem_item.adherence_status != "not_acknowledged":
                    continue
                seen_ids.add(rem_item.reminder_id)
                follow_ups.append(
                    await self._deliver_reminder_into_conversation(elder_id, session_id, rem_item, now_utc)
                )

            # 2. Also check any newly due medication right now at this safe boundary
            for g in self.get_due_unacknowledged_medication_groups(elder_id, now_utc):
                if g["reminder_id"] in seen_ids:
                    continue
                rem_item = self._register_pending_reminder_record(elder_id, g, now_utc, delivery_status="delivered")
                follow_ups.append(
                    await self._deliver_reminder_into_conversation(elder_id, session_id, rem_item, now_utc)
                )
            return follow_ups
        finally:
            self._in_flight_turns.discard(elder_id)

    def clear_in_flight(self, elder_id: str) -> None:
        self._in_flight_turns.discard(elder_id)

    # ------------------------------------------------------------------
    # 7. SCHEDULER CYCLE (CONCURRENCY-SAFE)
    # ------------------------------------------------------------------

    async def _evaluate_single_elder_locked(
        self,
        elder_id: str,
        now_utc: datetime,
        diagnostics: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[CareCheckinRecord], List[Dict[str, Any]], List[Dict[str, Any]]]:
        deliv, qd = await self.evaluate_due_medications_for_elder(elder_id, now_utc)
        chk = await self.evaluate_elder_checkin(elder_id, now_utc, diagnostics=diagnostics)
        return chk, deliv, qd

    async def run_for_elder(
        self,
        elder_id: str,
        now_dt: Optional[datetime] = None,
        force_pattern_refresh: bool = False,
    ) -> Dict[str, Any]:
        """
        Concurrency-safe single-elder evaluation using the exact same engine logic
        as `run_cycle`. Used by dev-only manual trigger endpoints on localhost.
        """
        async with self._eval_lock:
            now_utc = self.current_utc_now(now_dt)
            now_local = now_utc.astimezone(self.config.local_tz)
            pattern = self.get_elder_pattern(elder_id, now_utc, force_refresh=force_pattern_refresh)
            diag: Dict[str, Any] = {}
            chk, deliv, qd = await self._evaluate_single_elder_locked(elder_id, now_utc, diagnostics=diag)
            return {
                "elder_id": elder_id,
                "evaluated_at_utc": now_utc.isoformat(),
                "evaluated_at_local": now_local.isoformat(),
                "diagnostic": diag,
                "pattern": {
                    "insufficient_history": pattern.insufficient_history,
                    "session_count_30d": pattern.session_count,
                    "usual_slots": [
                        {"slot_index": s, "time_label": _slot_label(s), "count": pattern.slot_counts.get(s, 0)}
                        for s in pattern.usual_slots
                    ],
                    "fallback_times": [f"{h:02d}:{m:02d}" for h, m in pattern.fallback_times],
                },
                "checkin_initiated": chk.model_dump() if chk is not None else None,
                "reminders_delivered": deliv,
                "reminders_queued": qd,
            }

    async def run_cycle(self, now_dt: Optional[datetime] = None) -> ProactiveEvaluateResponse:
        """
        Single concurrency-safe scheduler pass over all active elders.
        Protected by an asyncio.Lock and atomic DB guards so multiple rapid
        scheduler runs cannot duplicate check-ins or reminders.
        """
        async with self._eval_lock:
            now_utc = self.current_utc_now(now_dt)
            elders = self.db.list_active_elders()
            checkins_initiated: List[Dict[str, Any]] = []
            reminders_delivered: List[Dict[str, Any]] = []
            reminders_queued: List[Dict[str, Any]] = []

            for elder in elders:
                try:
                    chk, deliv, qd = await self._evaluate_single_elder_locked(elder.elder_id, now_utc)
                    reminders_delivered.extend(deliv)
                    reminders_queued.extend(qd)
                    if chk is not None:
                        checkins_initiated.append(chk.model_dump())
                except Exception as exc:
                    logger.error("Proactive evaluation error for %s: %s", elder.elder_id, exc)

            return ProactiveEvaluateResponse(
                checked_elders=len(elders),
                checkins_initiated=checkins_initiated,
                reminders_delivered=reminders_delivered,
                reminders_queued=reminders_queued,
            )

    async def scheduler_loop(self, stop_event: asyncio.Event) -> None:
        """Background asyncio loop run from FastAPI lifespan."""
        self._scheduler_wakeup_event = asyncio.Event()
        while not stop_event.is_set():
            try:
                await self.run_cycle()
            except Exception as exc:
                logger.warning("Proactive scheduler loop error: %s", exc)
            self._scheduler_wakeup_event.clear()
            stop_task = asyncio.create_task(stop_event.wait())
            wake_task = asyncio.create_task(self._scheduler_wakeup_event.wait())
            try:
                done, pending = await asyncio.wait(
                    [stop_task, wake_task],
                    timeout=self.config.check_interval_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()
                    try:
                        await t
                    except asyncio.CancelledError:
                        pass
            except asyncio.CancelledError:
                for t in (stop_task, wake_task):
                    if not t.done():
                        t.cancel()
                raise


_global_proactive_engine: Optional[ProactiveCareEngine] = None


def get_proactive_engine() -> ProactiveCareEngine:
    global _global_proactive_engine
    if _global_proactive_engine is None:
        _global_proactive_engine = ProactiveCareEngine()
    return _global_proactive_engine


# ----------------------------------------------------------------------
# FASTAPI ROUTER FOR CLIENT POLLING & INSPECTION
# ----------------------------------------------------------------------

router = APIRouter(prefix="/api/proactive", tags=["Proactive Check-ins"])


@router.get(
    "/pending/{elder_id}",
    summary="Fetch undelivered proactive check-in messages for an elder",
)
def get_pending_proactive_messages(elder_id: str):
    """
    Allows the Flutter client (on startup, resume, or lightweight background poll)
    to receive proactive conversations initiated by the backend while the chat
    screen was closed or in the background.
    """
    db = get_proactive_engine().db
    pending_checkins = db.get_pending_delivery_care_checkins(elder_id)
    pending_reminders = [
        r.model_dump()
        for r in db.get_reminder_history(elder_id, limit=10)
        if r.delivery_status == "delivered" and r.adherence_status == "not_acknowledged"
    ]
    return {
        "elder_id": elder_id,
        "checkins": [c.model_dump() for c in pending_checkins],
        "unacknowledged_reminders": pending_reminders,
    }


@router.post(
    "/{checkin_id}/delivered",
    summary="Mark a proactive check-in message as delivered to client",
)
def mark_checkin_delivered(checkin_id: str):
    db = get_proactive_engine().db
    updated = db.update_care_checkin(checkin_id, delivered_to_client=True)
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Proactive check-in '{checkin_id}' not found.",
        )
    return {"ok": True, "checkin": updated.model_dump()}


@router.get(
    "/pattern/{elder_id}",
    summary="Inspect learned 30-minute interaction frequency pattern for an elder",
)
def get_elder_interaction_pattern(elder_id: str, refresh: bool = Query(False)):
    engine = get_proactive_engine()
    pattern = engine.get_elder_pattern(elder_id, force_refresh=refresh)
    return {
        "elder_id": elder_id,
        "insufficient_history": pattern.insufficient_history,
        "session_count_30d": pattern.session_count,
        "usual_slots": [
            {"slot_index": s, "time_label": _slot_label(s), "count": pattern.slot_counts.get(s, 0)}
            for s in pattern.usual_slots
        ],
        "fallback_times": [f"{h:02d}:{m:02d}" for h, m in pattern.fallback_times],
        "computed_at": pattern.computed_at.isoformat(),
    }


@router.post(
    "/evaluate",
    response_model=ProactiveEvaluateResponse,
    summary="Trigger one proactive check-in and medication reminder evaluation cycle",
)
async def trigger_proactive_evaluation():
    engine = get_proactive_engine()
    return await engine.run_cycle()


# ----------------------------------------------------------------------
# DEVELOPMENT-ONLY LOCALHOST TESTING ENDPOINTS (DISABLED IN PRODUCTION)
# ----------------------------------------------------------------------

def _require_proactive_dev_mode() -> None:
    if not is_proactive_dev_mode():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Development testing endpoints are disabled in production.",
        )


def _parse_dev_simulated_time(raw_iso: Optional[str], local_tz: timezone) -> Optional[datetime]:
    if not raw_iso or not raw_iso.strip():
        return None
    cleaned = raw_iso.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid simulated_time ISO format '{raw_iso}': {exc}",
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz)
    return dt.astimezone(timezone.utc)


def _dev_status_payload(engine: ProactiveCareEngine) -> Dict[str, Any]:
    sim_utc = engine._simulated_now_utc
    return {
        "dev_mode": True,
        "config": asdict(engine.config),
        "simulated_now_utc": sim_utc.isoformat() if sim_utc else None,
        "simulated_now_local": sim_utc.astimezone(engine.config.local_tz).isoformat() if sim_utc else None,
    }


@router.get(
    "/dev/status",
    summary="[DEV ONLY] Inspect proactive engine config and simulated clock",
)
def get_proactive_dev_status():
    _require_proactive_dev_mode()
    return _dev_status_payload(get_proactive_engine())


@router.post(
    "/dev/config",
    summary="[DEV ONLY] Configure short grace periods, intervals, or simulated time for localhost testing",
)
def update_proactive_dev_config(payload: ProactiveDevConfigRequest):
    _require_proactive_dev_mode()
    engine = get_proactive_engine()
    updates = payload.model_dump(
        exclude={"simulated_time", "clear_simulated_time", "reset"},
        exclude_none=True,
    )
    try:
        engine.apply_dev_config(updates, reset=payload.reset)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if payload.clear_simulated_time:
        engine.set_simulated_now(None)
    elif payload.simulated_time is not None:
        engine.set_simulated_now(_parse_dev_simulated_time(payload.simulated_time, engine.config.local_tz))

    return _dev_status_payload(engine)


@router.post(
    "/dev/trigger/{elder_id}",
    summary="[DEV ONLY] Manually invoke the real proactive check-in engine for one elder",
)
async def trigger_proactive_for_elder_dev(
    elder_id: str,
    payload: Optional[ProactiveDevTriggerRequest] = None,
):
    _require_proactive_dev_mode()
    engine = get_proactive_engine()
    elder = engine.db.get_elder_by_id(elder_id)
    if not elder:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Elder '{elder_id}' not found.",
        )

    req = payload or ProactiveDevTriggerRequest()
    sim_dt = _parse_dev_simulated_time(req.simulated_time, engine.config.local_tz)
    return await engine.run_for_elder(
        elder_id=elder_id,
        now_dt=sim_dt,
        force_pattern_refresh=req.refresh_pattern,
    )
