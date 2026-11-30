"""
Central Database Connector (MongoDB with resilient local SQLite mirror).
Provides modular persistence for:
- Elder profiles & account credentials
- Chat messages & conversation sessions
- Sentiment records
- Medicines & medication logs
- Health diary entries
- Proactive care check-ins
- Client synchronization operations
"""

import os
import sqlite3
import json
import logging
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any
from pathlib import Path

from .schemas import (
    ElderInDB,
    ElderProfile,
    ChatMessageRecord,
    ConversationSession,
    InteractionSession,
    InteractionType,
    InteractionSource,
    SessionStatus,
    Medicine,
    MedicationLog,
    MedicationReminderHistoryItem,
    DeliveryStatus,
    AdherenceStatus,
    HealthDiaryEntry,
    CareCheckinRecord,
    SyncOperation,
    SyncBatchResponse,
    CaregiverInDB,
    CaregiverProfile,
    EmergencyAlert,
    EmergencyAlertStatus,
    EmergencyLocation,
)

logger = logging.getLogger(__name__)

DEFAULT_SQLITE_CENTRAL_PATH = Path(__file__).resolve().parent.parent / "eldercare_central.db"


class CentralDatabase:
    """
    Modular central database that targets MongoDB if available and configured,
    with an automatic persistent SQLite mirror so the system runs cleanly in all environments.
    """

    def __init__(self, mongo_uri: Optional[str] = None, sqlite_path: Optional[Path] = None, auto_backfill: bool = True):
        self.mongo_uri = mongo_uri or os.getenv("MONGO_URI")
        self.sqlite_path = sqlite_path or DEFAULT_SQLITE_CENTRAL_PATH
        self.mongo_client = None
        self.mongo_db = None
        self.using_mongo = False

        self._init_sqlite_schema()
        if auto_backfill:
            self.backfill_interaction_sessions()
        self._try_connect_mongo()

    def _try_connect_mongo(self):
        """Attempts to connect to MongoDB if MONGO_URI is set."""
        if not self.mongo_uri:
            logger.info("MONGO_URI not specified. Using local central SQLite storage.")
            return

        try:
            from pymongo import MongoClient
            client = MongoClient(self.mongo_uri, serverSelectionTimeoutMS=2000)
            # Trigger server check
            client.admin.command('ping')
            self.mongo_client = client
            db_name = os.getenv("MONGO_DB_NAME", "eldercare")
            self.mongo_db = client[db_name]
            self.using_mongo = True
            logger.info(f"Connected to central MongoDB ({db_name}) successfully.")
        except Exception as e:
            logger.warning(f"Could not connect to MongoDB ({e}). Falling back to local central database.")
            self.using_mongo = False

    def _init_sqlite_schema(self):
        """Ensures all central tables and indexes exist in SQLite."""
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS elders (
                    elder_id TEXT PRIMARY KEY,
                    login_identifier TEXT UNIQUE NOT NULL,
                    hashed_password TEXT NOT NULL,
                    name TEXT NOT NULL,
                    preferred_language TEXT NOT NULL,
                    emergency_contact TEXT,
                    caregiver_name TEXT,
                    caregiver_linking_code TEXT UNIQUE NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    gender TEXT,
                    date_of_birth TEXT,
                    age INTEGER,
                    phone_number TEXT,
                    address TEXT,
                    caregiver_relationship TEXT,
                    caregiver_phone TEXT,
                    caregiver_email TEXT
                );
            """)

            # Auto-migrate elder columns if elders table existed prior
            for col, col_type in [
                ("gender", "TEXT"),
                ("date_of_birth", "TEXT"),
                ("age", "INTEGER"),
                ("phone_number", "TEXT"),
                ("address", "TEXT"),
                ("caregiver_relationship", "TEXT"),
                ("caregiver_phone", "TEXT"),
                ("caregiver_email", "TEXT"),
            ]:
                try:
                    conn.execute(f"ALTER TABLE elders ADD COLUMN {col} {col_type};")
                except sqlite3.OperationalError:
                    pass
            conn.execute("""
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id TEXT PRIMARY KEY,
                    elder_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    audio_url TEXT,
                    timestamp TEXT NOT NULL,
                    metadata_json TEXT,
                    FOREIGN KEY (elder_id) REFERENCES elders(elder_id)
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS medicines (
                    id TEXT PRIMARY KEY,
                    elder_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    dosage TEXT NOT NULL,
                    schedules_json TEXT NOT NULL,
                    instructions TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    prescribed_by TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (elder_id) REFERENCES elders(elder_id)
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS medication_logs (
                    id TEXT PRIMARY KEY,
                    elder_id TEXT NOT NULL,
                    medicine_id TEXT NOT NULL,
                    medicine_name TEXT NOT NULL,
                    scheduled_time TEXT NOT NULL,
                    taken_status TEXT NOT NULL,
                    taken_at TEXT,
                    notes TEXT,
                    timestamp TEXT NOT NULL,
                    FOREIGN KEY (elder_id) REFERENCES elders(elder_id)
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS health_diary (
                    id TEXT PRIMARY KEY,
                    elder_id TEXT NOT NULL,
                    date TEXT NOT NULL,
                    mood_rating INTEGER,
                    sleep_quality TEXT,
                    pain_level INTEGER,
                    notes TEXT,
                    recorded_at TEXT NOT NULL,
                    FOREIGN KEY (elder_id) REFERENCES elders(elder_id)
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sync_audit (
                    operation_id TEXT PRIMARY KEY,
                    elder_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    client_timestamp TEXT NOT NULL,
                    server_timestamp TEXT NOT NULL
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS caregivers (
                    caregiver_id TEXT PRIMARY KEY,
                    email TEXT UNIQUE NOT NULL,
                    hashed_password TEXT NOT NULL,
                    name TEXT NOT NULL,
                    phone TEXT,
                    role TEXT NOT NULL DEFAULT 'family',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS caregiver_elder_links (
                    caregiver_id TEXT NOT NULL,
                    elder_id TEXT NOT NULL,
                    linked_at TEXT NOT NULL,
                    PRIMARY KEY (caregiver_id, elder_id),
                    FOREIGN KEY (caregiver_id) REFERENCES caregivers(caregiver_id),
                    FOREIGN KEY (elder_id) REFERENCES elders(elder_id)
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id TEXT PRIMARY KEY,
                    elder_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    time TEXT NOT NULL,
                    type TEXT NOT NULL DEFAULT 'Supplement',
                    dose TEXT NOT NULL DEFAULT '',
                    done INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (elder_id) REFERENCES elders(elder_id)
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS emergency_alerts (
                    id TEXT PRIMARY KEY,
                    elder_id TEXT NOT NULL,
                    elder_name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    timestamp TEXT NOT NULL,
                    location_latitude REAL,
                    location_longitude REAL,
                    location_address TEXT,
                    location_accuracy REAL,
                    emergency_contact TEXT,
                    caregiver_name TEXT,
                    caregiver_phone TEXT,
                    notes TEXT,
                    acknowledged_by TEXT,
                    acknowledged_at TEXT,
                    resolved_by TEXT,
                    resolved_at TEXT,
                    FOREIGN KEY (elder_id) REFERENCES elders(elder_id)
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_emergency_alerts_elder ON emergency_alerts(elder_id, status);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_emergency_alerts_status ON emergency_alerts(status);")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS medication_reminder_history (
                    reminder_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    medication_id TEXT NOT NULL,
                    medicine_name TEXT NOT NULL,
                    dosage TEXT NOT NULL,
                    scheduled_datetime TEXT NOT NULL,
                    notification_delivered_at TEXT,
                    acknowledged_at TEXT,
                    reminder_message TEXT NOT NULL,
                    delivery_status TEXT NOT NULL DEFAULT 'pending',
                    adherence_status TEXT NOT NULL DEFAULT 'not_acknowledged',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES elders(elder_id)
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rem_hist_user_time ON medication_reminder_history(user_id, scheduled_datetime);")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS interaction_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    elder_id TEXT NOT NULL,
                    start_time TEXT NOT NULL,
                    end_time TEXT,
                    duration REAL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    user_message_count INTEGER NOT NULL DEFAULT 0,
                    assistant_message_count INTEGER NOT NULL DEFAULT 0,
                    interaction_type TEXT NOT NULL DEFAULT 'user_initiated',
                    interaction_source TEXT NOT NULL DEFAULT 'unknown',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(elder_id, session_id),
                    FOREIGN KEY (elder_id) REFERENCES elders(elder_id)
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_interaction_sessions_elder_time ON interaction_sessions(elder_id, start_time);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_interaction_sessions_status ON interaction_sessions(elder_id, status);")
            conn.commit()

    # ==========================================================================
    # ELDER ACCOUNTS & PROFILES
    # ==========================================================================

    def save_elder(self, elder: ElderInDB) -> ElderProfile:
        """Saves a new elder profile with hashed credentials."""
        # 1. MongoDB if active
        if self.using_mongo and self.mongo_db is not None:
            doc = elder.model_dump()
            self.mongo_db.elders.replace_one({"elder_id": elder.elder_id}, doc, upsert=True)

        # 2. SQLite mirror
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO elders 
                (elder_id, login_identifier, hashed_password, name, preferred_language,
                 emergency_contact, caregiver_name, caregiver_linking_code, created_at, updated_at, is_active,
                 gender, date_of_birth, age, phone_number, address,
                 caregiver_relationship, caregiver_phone, caregiver_email)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                elder.elder_id,
                elder.login_identifier.strip().lower(),
                elder.hashed_password,
                elder.name.strip(),
                elder.preferred_language.value,
                elder.emergency_contact,
                elder.caregiver_name,
                elder.caregiver_linking_code,
                elder.created_at,
                elder.updated_at,
                1 if elder.is_active else 0,
                elder.gender,
                elder.date_of_birth,
                elder.age,
                elder.phone_number,
                elder.address,
                elder.caregiver_relationship,
                elder.caregiver_phone,
                elder.caregiver_email,
            ))
            conn.commit()

        return ElderProfile(
            elder_id=elder.elder_id,
            login_identifier=elder.login_identifier,
            name=elder.name,
            preferred_language=elder.preferred_language,
            emergency_contact=elder.emergency_contact,
            caregiver_name=elder.caregiver_name,
            caregiver_relationship=elder.caregiver_relationship,
            caregiver_phone=elder.caregiver_phone,
            caregiver_email=elder.caregiver_email,
            caregiver_linking_code=elder.caregiver_linking_code,
            gender=elder.gender,
            date_of_birth=elder.date_of_birth,
            age=elder.age,
            phone_number=elder.phone_number,
            address=elder.address,
            created_at=elder.created_at,
            updated_at=elder.updated_at,
            is_active=elder.is_active,
        )

    def update_elder_profile(self, elder_id: str, updates: Dict[str, Any], conn: Optional[sqlite3.Connection] = None) -> Optional[ElderProfile]:
        """Updates profile details for the given authenticated elder."""
        now = datetime.now(timezone.utc).isoformat()
        clean_updates = dict(updates)
        clean_updates["updated_at"] = now

        # Convert enum to value if present
        if "preferred_language" in clean_updates and hasattr(clean_updates["preferred_language"], "value"):
            clean_updates["preferred_language"] = clean_updates["preferred_language"].value

        # Normalize gender: allow explicit None or "" to clear/unset
        if "gender" in clean_updates:
            g = clean_updates["gender"]
            if g is None or str(g).strip() == "" or str(g).lower() == "none":
                clean_updates["gender"] = None
            else:
                clean_updates["gender"] = str(g).strip().lower()

        # Update MongoDB if active
        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.elders.update_one({"elder_id": elder_id}, {"$set": clean_updates})

        # Update SQLite mirror
        allowed_cols = [
            "name", "preferred_language", "gender", "date_of_birth", "age",
            "phone_number", "address", "emergency_contact", "updated_at"
        ]
        set_clauses = []
        params = []
        for k in allowed_cols:
            if k in clean_updates:
                set_clauses.append(f"{k} = ?")
                params.append(clean_updates[k])

        if set_clauses:
            params.append(elder_id)
            if conn is not None:
                conn.execute(f"UPDATE elders SET {', '.join(set_clauses)} WHERE elder_id = ?", tuple(params))
            else:
                with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as local_conn:
                    local_conn.execute(f"UPDATE elders SET {', '.join(set_clauses)} WHERE elder_id = ?", tuple(params))
                    local_conn.commit()

        return self.get_elder_by_id(elder_id)

    def update_elder_caregiver(self, elder_id: str, updates: Dict[str, Any], conn: Optional[sqlite3.Connection] = None) -> Optional[ElderProfile]:
        """Updates linked caregiver contact details on the elder's record."""
        now = datetime.now(timezone.utc).isoformat()
        clean_updates = dict(updates)
        clean_updates["updated_at"] = now

        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.elders.update_one({"elder_id": elder_id}, {"$set": clean_updates})

        allowed_cols = [
            "caregiver_name", "caregiver_relationship", "caregiver_phone",
            "caregiver_email", "emergency_contact", "updated_at"
        ]
        set_clauses = []
        params = []
        for k in allowed_cols:
            if k in clean_updates:
                set_clauses.append(f"{k} = ?")
                params.append(clean_updates[k])

        if set_clauses:
            params.append(elder_id)
            if conn is not None:
                conn.execute(f"UPDATE elders SET {', '.join(set_clauses)} WHERE elder_id = ?", tuple(params))
            else:
                with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as local_conn:
                    local_conn.execute(f"UPDATE elders SET {', '.join(set_clauses)} WHERE elder_id = ?", tuple(params))
                    local_conn.commit()

        return self.get_elder_by_id(elder_id)

    def get_elder_by_identifier(self, login_identifier: str) -> Optional[ElderInDB]:
        """Retrieves an elder by username or phone number (for login)."""
        clean_id = login_identifier.strip().lower()

        if self.using_mongo and self.mongo_db is not None:
            doc = self.mongo_db.elders.find_one({"login_identifier": clean_id})
            if doc:
                doc.pop("_id", None)
                return ElderInDB(**doc)

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM elders WHERE login_identifier = ?", (clean_id,))
            row = cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            data["is_active"] = bool(data["is_active"])
            return ElderInDB(**data)

    def get_elder_by_id(self, elder_id: str) -> Optional[ElderProfile]:
        """Retrieves public elder profile without password hash."""
        if self.using_mongo and self.mongo_db is not None:
            doc = self.mongo_db.elders.find_one({"elder_id": elder_id})
            if doc:
                doc.pop("_id", None)
                doc.pop("hashed_password", None)
                return ElderProfile(**doc)

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM elders WHERE elder_id = ?", (elder_id,))
            row = cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            data.pop("hashed_password", None)
            data["is_active"] = bool(data["is_active"])
            return ElderProfile(**data)

    def get_elder_by_linking_code(self, linking_code: str) -> Optional[ElderProfile]:
        """Finds elder profile by 6-digit caregiver code (for future MERN link)."""
        code = linking_code.strip().upper()
        if self.using_mongo and self.mongo_db is not None:
            doc = self.mongo_db.elders.find_one({"caregiver_linking_code": code})
            if doc:
                doc.pop("_id", None)
                doc.pop("hashed_password", None)
                return ElderProfile(**doc)

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM elders WHERE caregiver_linking_code = ?", (code,))
            row = cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            data.pop("hashed_password", None)
            data["is_active"] = bool(data["is_active"])
            return ElderProfile(**data)

    # ==========================================================================
    # CHAT MESSAGES, HISTORY & INTERACTION SESSIONS
    # ==========================================================================

    @staticmethod
    def _parse_iso_dt(ts: Optional[str]) -> Optional[datetime]:
        """Parses an ISO-8601 timestamp safely into a timezone-aware UTC datetime."""
        if not ts or not isinstance(ts, str):
            return None
        try:
            cleaned = ts.strip()
            if cleaned.endswith("Z"):
                cleaned = cleaned[:-1] + "+00:00"
            dt = datetime.fromisoformat(cleaned)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            return None

    @classmethod
    def _earlier_iso(cls, ts_a: Optional[str], ts_b: Optional[str]) -> str:
        """Returns the chronologically earlier ISO timestamp."""
        if not ts_a:
            return ts_b or datetime.now(timezone.utc).isoformat()
        if not ts_b:
            return ts_a
        dt_a = cls._parse_iso_dt(ts_a)
        dt_b = cls._parse_iso_dt(ts_b)
        if dt_a and dt_b:
            return ts_a if dt_a <= dt_b else ts_b
        return min(ts_a, ts_b)

    @classmethod
    def _later_iso(cls, ts_a: Optional[str], ts_b: Optional[str]) -> Optional[str]:
        """Returns the chronologically later ISO timestamp."""
        if not ts_a:
            return ts_b
        if not ts_b:
            return ts_a
        dt_a = cls._parse_iso_dt(ts_a)
        dt_b = cls._parse_iso_dt(ts_b)
        if dt_a and dt_b:
            return ts_a if dt_a >= dt_b else ts_b
        return max(ts_a, ts_b)

    @classmethod
    def _compute_duration_seconds(cls, start_iso: str, end_iso: Optional[str]) -> Optional[float]:
        """Computes non-negative session duration in seconds between start and end timestamps."""
        if not start_iso or not end_iso:
            return None
        dt_start = cls._parse_iso_dt(start_iso)
        dt_end = cls._parse_iso_dt(end_iso)
        if not dt_start or not dt_end:
            return None
        return round(max(0.0, (dt_end - dt_start).total_seconds()), 2)

    @staticmethod
    def _normalize_interaction_type(value: Optional[str]) -> str:
        val = (value or "").strip().lower()
        if val in (InteractionType.SYSTEM_INITIATED.value, "system", "proactive"):
            return InteractionType.SYSTEM_INITIATED.value
        return InteractionType.USER_INITIATED.value

    @staticmethod
    def _normalize_interaction_source(value: Optional[str]) -> str:
        val = (value or "").strip().lower()
        valid = {
            InteractionSource.VOICE.value,
            InteractionSource.TEXT.value,
            InteractionSource.OCR.value,
            InteractionSource.PROACTIVE_REMINDER.value,
            InteractionSource.MIXED.value,
            InteractionSource.UNKNOWN.value,
        }
        if val in valid:
            return val
        return InteractionSource.UNKNOWN.value

    @classmethod
    def _merge_interaction_source(cls, existing: Optional[str], incoming: Optional[str]) -> str:
        ex = cls._normalize_interaction_source(existing)
        inc = cls._normalize_interaction_source(incoming)
        if inc == InteractionSource.UNKNOWN.value:
            return ex
        if ex == InteractionSource.UNKNOWN.value:
            return inc
        if ex == inc:
            return ex
        return InteractionSource.MIXED.value

    @classmethod
    def _merge_interaction_type(cls, existing: Optional[str], incoming: Optional[str]) -> str:
        ex = (existing or "").strip().lower()
        inc = (incoming or "").strip().lower()
        if ex == InteractionType.SYSTEM_INITIATED.value or inc == InteractionType.SYSTEM_INITIATED.value:
            return InteractionType.SYSTEM_INITIATED.value
        return InteractionType.USER_INITIATED.value

    @staticmethod
    def _normalize_session_status(value: Optional[str]) -> str:
        val = (value or "").strip().lower()
        valid = {
            SessionStatus.ACTIVE.value,
            SessionStatus.COMPLETED.value,
            SessionStatus.INTERRUPTED.value,
            SessionStatus.INCOMPLETE.value,
        }
        return val if val in valid else SessionStatus.COMPLETED.value

    def _mirror_session_to_mongo(self, session: InteractionSession):
        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.interaction_sessions.replace_one(
                {"elder_id": session.elder_id, "session_id": session.session_id},
                session.model_dump(),
                upsert=True,
            )

    def _upsert_session_from_messages_conn(
        self,
        conn: sqlite3.Connection,
        elder_id: str,
        session_id: str,
        fallback_start_time: str,
        interaction_type: Optional[str] = None,
        interaction_source: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> InteractionSession:
        """
        Recomputes message counts from chat_messages inside the active transaction
        and upserts the single interaction_sessions record for (elder_id, session_id).
        """
        now_iso = now_iso or datetime.now(timezone.utc).isoformat()
        conn.row_factory = sqlite3.Row

        agg = conn.execute("""
            SELECT
                COUNT(*) AS total_count,
                COALESCE(SUM(CASE WHEN LOWER(role) = 'user' THEN 1 ELSE 0 END), 0) AS user_count,
                COALESCE(SUM(CASE WHEN LOWER(role) IN ('assistant', 'model') THEN 1 ELSE 0 END), 0) AS assistant_count,
                MIN(timestamp) AS min_ts,
                MAX(timestamp) AS max_ts
            FROM chat_messages
            WHERE elder_id = ? AND session_id = ?
        """, (elder_id, session_id)).fetchone()

        total_count = int(agg["total_count"] or 0)
        user_count = int(agg["user_count"] or 0)
        assistant_count = int(agg["assistant_count"] or 0)
        min_ts = agg["min_ts"] or fallback_start_time
        max_ts = agg["max_ts"]

        existing_row = conn.execute(
            "SELECT * FROM interaction_sessions WHERE elder_id = ? AND session_id = ?",
            (elder_id, session_id),
        ).fetchone()

        if existing_row:
            start_time = self._earlier_iso(existing_row["start_time"], min_ts)
            merged_type = (
                self._merge_interaction_type(existing_row["interaction_type"], interaction_type)
                if interaction_type
                else existing_row["interaction_type"]
            )
            merged_source = self._merge_interaction_source(existing_row["interaction_source"], interaction_source)
            status = existing_row["status"]
            end_time = existing_row["end_time"]
            duration = existing_row["duration"]
            created_at = existing_row["created_at"]

            if status in (SessionStatus.COMPLETED.value, SessionStatus.INTERRUPTED.value, SessionStatus.INCOMPLETE.value):
                # If an offline message synced after session ended, ensure end_time/duration reflect it
                if max_ts:
                    end_time = self._later_iso(end_time, max_ts)
                    duration = self._compute_duration_seconds(start_time, end_time)
                if status == SessionStatus.INCOMPLETE.value and user_count >= 1 and assistant_count >= 1:
                    status = SessionStatus.COMPLETED.value
        else:
            start_time = min_ts or fallback_start_time
            merged_type = self._normalize_interaction_type(interaction_type)
            merged_source = self._normalize_interaction_source(interaction_source)
            status = SessionStatus.ACTIVE.value
            end_time = None
            duration = None
            created_at = now_iso

        conn.execute("""
            INSERT INTO interaction_sessions (
                session_id, elder_id, start_time, end_time, duration,
                message_count, user_message_count, assistant_message_count,
                interaction_type, interaction_source, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(elder_id, session_id) DO UPDATE SET
                start_time = excluded.start_time,
                end_time = excluded.end_time,
                duration = excluded.duration,
                message_count = excluded.message_count,
                user_message_count = excluded.user_message_count,
                assistant_message_count = excluded.assistant_message_count,
                interaction_type = excluded.interaction_type,
                interaction_source = excluded.interaction_source,
                status = excluded.status,
                updated_at = excluded.updated_at
        """, (
            session_id,
            elder_id,
            start_time,
            end_time,
            duration,
            total_count,
            user_count,
            assistant_count,
            merged_type,
            merged_source,
            status,
            created_at,
            now_iso,
        ))

        row = conn.execute(
            "SELECT * FROM interaction_sessions WHERE elder_id = ? AND session_id = ?",
            (elder_id, session_id),
        ).fetchone()
        return InteractionSession(**dict(row))

    def start_interaction_session(
        self,
        elder_id: str,
        session_id: str,
        start_time: Optional[str] = None,
        interaction_type: Optional[str] = None,
        interaction_source: Optional[str] = None,
        conn: Optional[sqlite3.Connection] = None,
    ) -> InteractionSession:
        """
        Idempotently starts or retrieves the single interaction_sessions record
        for (elder_id, session_id). Never creates duplicate rows.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        resolved_start = start_time or now_iso
        norm_type = self._normalize_interaction_type(interaction_type) if interaction_type else None
        norm_source = self._normalize_interaction_source(interaction_source) if interaction_source else None

        def _exec(active_conn: sqlite3.Connection) -> InteractionSession:
            active_conn.row_factory = sqlite3.Row
            existing = active_conn.execute(
                "SELECT * FROM interaction_sessions WHERE elder_id = ? AND session_id = ?",
                (elder_id, session_id),
            ).fetchone()

            if existing:
                eff_start = self._earlier_iso(existing["start_time"], resolved_start)
                eff_type = self._merge_interaction_type(existing["interaction_type"], norm_type) if norm_type else existing["interaction_type"]
                eff_source = self._merge_interaction_source(existing["interaction_source"], norm_source)
                active_conn.execute("""
                    UPDATE interaction_sessions
                    SET start_time = ?, interaction_type = ?, interaction_source = ?, updated_at = ?
                    WHERE elder_id = ? AND session_id = ?
                """, (eff_start, eff_type, eff_source, now_iso, elder_id, session_id))
            else:
                agg = active_conn.execute("""
                    SELECT
                        COUNT(*) AS total_count,
                        COALESCE(SUM(CASE WHEN LOWER(role) = 'user' THEN 1 ELSE 0 END), 0) AS user_count,
                        COALESCE(SUM(CASE WHEN LOWER(role) IN ('assistant', 'model') THEN 1 ELSE 0 END), 0) AS assistant_count,
                        MIN(timestamp) AS min_ts
                    FROM chat_messages
                    WHERE elder_id = ? AND session_id = ?
                """, (elder_id, session_id)).fetchone()
                total_count = int(agg["total_count"] or 0)
                user_count = int(agg["user_count"] or 0)
                assistant_count = int(agg["assistant_count"] or 0)
                eff_start = self._earlier_iso(agg["min_ts"], resolved_start) if agg["min_ts"] else resolved_start

                active_conn.execute("""
                    INSERT INTO interaction_sessions (
                        session_id, elder_id, start_time, end_time, duration,
                        message_count, user_message_count, assistant_message_count,
                        interaction_type, interaction_source, status, created_at, updated_at
                    )
                    VALUES (?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(elder_id, session_id) DO NOTHING
                """, (
                    session_id,
                    elder_id,
                    eff_start,
                    total_count,
                    user_count,
                    assistant_count,
                    norm_type or InteractionType.USER_INITIATED.value,
                    norm_source or InteractionSource.UNKNOWN.value,
                    SessionStatus.ACTIVE.value,
                    now_iso,
                    now_iso,
                ))

            row = active_conn.execute(
                "SELECT * FROM interaction_sessions WHERE elder_id = ? AND session_id = ?",
                (elder_id, session_id),
            ).fetchone()
            return InteractionSession(**dict(row))

        if conn is not None:
            session_obj = _exec(conn)
        else:
            with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as local_conn:
                local_conn.execute("BEGIN IMMEDIATE")
                session_obj = _exec(local_conn)
                local_conn.commit()

        self._mirror_session_to_mongo(session_obj)
        return session_obj

    def end_interaction_session(
        self,
        elder_id: str,
        session_id: str,
        end_time: Optional[str] = None,
        status: str = SessionStatus.COMPLETED.value,
        conn: Optional[sqlite3.Connection] = None,
    ) -> Optional[InteractionSession]:
        """
        Ends an interaction session (completed, interrupted, or incomplete),
        recording end_time and computing duration in seconds. Idempotent.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        target_status = self._normalize_session_status(status)
        if target_status == SessionStatus.ACTIVE.value:
            target_status = SessionStatus.COMPLETED.value

        def _exec(active_conn: sqlite3.Connection) -> Optional[InteractionSession]:
            active_conn.row_factory = sqlite3.Row
            existing = active_conn.execute(
                "SELECT * FROM interaction_sessions WHERE elder_id = ? AND session_id = ?",
                (elder_id, session_id),
            ).fetchone()

            agg = active_conn.execute("""
                SELECT
                    COUNT(*) AS total_count,
                    COALESCE(SUM(CASE WHEN LOWER(role) = 'user' THEN 1 ELSE 0 END), 0) AS user_count,
                    COALESCE(SUM(CASE WHEN LOWER(role) IN ('assistant', 'model') THEN 1 ELSE 0 END), 0) AS assistant_count,
                    MIN(timestamp) AS min_ts,
                    MAX(timestamp) AS max_ts
                FROM chat_messages
                WHERE elder_id = ? AND session_id = ?
            """, (elder_id, session_id)).fetchone()

            total_count = int(agg["total_count"] or 0)
            user_count = int(agg["user_count"] or 0)
            assistant_count = int(agg["assistant_count"] or 0)
            min_ts = agg["min_ts"]
            max_ts = agg["max_ts"]

            if not existing:
                if total_count == 0 and not end_time:
                    return None
                start_time = min_ts or end_time or now_iso
                resolved_end = self._later_iso(end_time or now_iso, max_ts) or start_time
                resolved_end = self._later_iso(resolved_end, start_time) or start_time
                duration = self._compute_duration_seconds(start_time, resolved_end)
                active_conn.execute("""
                    INSERT INTO interaction_sessions (
                        session_id, elder_id, start_time, end_time, duration,
                        message_count, user_message_count, assistant_message_count,
                        interaction_type, interaction_source, status, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(elder_id, session_id) DO NOTHING
                """, (
                    session_id,
                    elder_id,
                    start_time,
                    resolved_end,
                    duration,
                    total_count,
                    user_count,
                    assistant_count,
                    InteractionType.USER_INITIATED.value,
                    InteractionSource.UNKNOWN.value,
                    target_status,
                    now_iso,
                    now_iso,
                ))
            else:
                start_time = self._earlier_iso(existing["start_time"], min_ts) if min_ts else existing["start_time"]
                # Idempotency guard: if already completed, keep existing end_time unless newer message arrived
                resolved_status = target_status
                if existing["status"] == SessionStatus.COMPLETED.value and resolved_status == SessionStatus.INTERRUPTED.value:
                    resolved_status = SessionStatus.COMPLETED.value

                candidate_end = end_time or now_iso
                if existing["status"] == SessionStatus.COMPLETED.value and existing["end_time"] and not end_time:
                    candidate_end = existing["end_time"]

                resolved_end = self._later_iso(candidate_end, max_ts)
                resolved_end = self._later_iso(resolved_end, start_time) or start_time
                duration = self._compute_duration_seconds(start_time, resolved_end)

                active_conn.execute("""
                    UPDATE interaction_sessions
                    SET start_time = ?,
                        end_time = ?,
                        duration = ?,
                        message_count = ?,
                        user_message_count = ?,
                        assistant_message_count = ?,
                        status = ?,
                        updated_at = ?
                    WHERE elder_id = ? AND session_id = ?
                """, (
                    start_time,
                    resolved_end,
                    duration,
                    total_count,
                    user_count,
                    assistant_count,
                    resolved_status,
                    now_iso,
                    elder_id,
                    session_id,
                ))

            row = active_conn.execute(
                "SELECT * FROM interaction_sessions WHERE elder_id = ? AND session_id = ?",
                (elder_id, session_id),
            ).fetchone()
            return InteractionSession(**dict(row)) if row else None

        if conn is not None:
            session_obj = _exec(conn)
        else:
            with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as local_conn:
                local_conn.execute("BEGIN IMMEDIATE")
                session_obj = _exec(local_conn)
                local_conn.commit()

        if session_obj is not None:
            self._mirror_session_to_mongo(session_obj)
        return session_obj

    def get_interaction_session(self, elder_id: str, session_id: str) -> Optional[InteractionSession]:
        """Retrieves a single interaction session for (elder_id, session_id)."""
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM interaction_sessions WHERE elder_id = ? AND session_id = ?",
                (elder_id, session_id),
            ).fetchone()
            return InteractionSession(**dict(row)) if row else None

    def get_interaction_sessions(
        self,
        elder_id: str,
        limit: int = 50,
        status: Optional[str] = None,
    ) -> List[InteractionSession]:
        """Lists interaction sessions for an elder ordered by most recent start_time."""
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            if status:
                rows = conn.execute("""
                    SELECT * FROM interaction_sessions
                    WHERE elder_id = ? AND status = ?
                    ORDER BY start_time DESC
                    LIMIT ?
                """, (elder_id, status, limit)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT * FROM interaction_sessions
                    WHERE elder_id = ?
                    ORDER BY start_time DESC
                    LIMIT ?
                """, (elder_id, limit)).fetchall()
            return [InteractionSession(**dict(r)) for r in rows]

    def backfill_interaction_sessions(self) -> Dict[str, int]:
        """
        Idempotently backfills interaction_sessions from existing chat_messages
        grouped by (elder_id, session_id). Never modifies chat_messages and
        never duplicates or overwrites existing interaction_sessions records.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        inserted = 0
        skipped = 0

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")

            existing_keys = {
                (r["elder_id"], r["session_id"])
                for r in conn.execute("SELECT elder_id, session_id FROM interaction_sessions").fetchall()
            }

            groups = conn.execute("""
                SELECT
                    elder_id,
                    session_id,
                    COUNT(*) AS total_count,
                    COALESCE(SUM(CASE WHEN LOWER(role) = 'user' THEN 1 ELSE 0 END), 0) AS user_count,
                    COALESCE(SUM(CASE WHEN LOWER(role) IN ('assistant', 'model') THEN 1 ELSE 0 END), 0) AS assistant_count,
                    COALESCE(SUM(CASE WHEN LOWER(role) = 'system' THEN 1 ELSE 0 END), 0) AS system_count,
                    MIN(timestamp) AS min_ts,
                    MAX(timestamp) AS max_ts
                FROM chat_messages
                GROUP BY elder_id, session_id
            """).fetchall()

            for g in groups:
                elder_id = g["elder_id"]
                session_id = g["session_id"]
                if (elder_id, session_id) in existing_keys:
                    skipped += 1
                    continue

                total_count = int(g["total_count"] or 0)
                user_count = int(g["user_count"] or 0)
                assistant_count = int(g["assistant_count"] or 0)
                system_count = int(g["system_count"] or 0)
                start_time = g["min_ts"] or now_iso
                end_time = g["max_ts"] or start_time
                duration = self._compute_duration_seconds(start_time, end_time)

                # Extract interaction_type and interaction_source from metadata_json if present
                meta_rows = conn.execute(
                    "SELECT role, metadata_json FROM chat_messages WHERE elder_id = ? AND session_id = ? ORDER BY timestamp ASC",
                    (elder_id, session_id),
                ).fetchall()

                inferred_type = (
                    InteractionType.SYSTEM_INITIATED.value
                    if system_count > 0
                    else InteractionType.USER_INITIATED.value
                )
                inferred_source = InteractionSource.UNKNOWN.value

                for mr in meta_rows:
                    raw_meta = mr["metadata_json"]
                    if not raw_meta:
                        continue
                    try:
                        meta = json.loads(raw_meta) if isinstance(raw_meta, str) else raw_meta
                    except Exception:
                        meta = {}
                    if isinstance(meta, dict):
                        if meta.get("interaction_type"):
                            inferred_type = self._merge_interaction_type(inferred_type, meta.get("interaction_type"))
                        if meta.get("interaction_source"):
                            inferred_source = self._merge_interaction_source(inferred_source, meta.get("interaction_source"))

                # Mark historical sessions completed ONLY when two-way exchange data supports it
                if user_count >= 1 and (assistant_count >= 1 or system_count >= 1):
                    status = SessionStatus.COMPLETED.value
                else:
                    status = SessionStatus.INCOMPLETE.value

                cur = conn.execute("""
                    INSERT OR IGNORE INTO interaction_sessions (
                        session_id, elder_id, start_time, end_time, duration,
                        message_count, user_message_count, assistant_message_count,
                        interaction_type, interaction_source, status, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    session_id,
                    elder_id,
                    start_time,
                    end_time,
                    duration,
                    total_count,
                    user_count,
                    assistant_count,
                    inferred_type,
                    inferred_source,
                    status,
                    now_iso,
                    now_iso,
                ))
                if cur.rowcount > 0:
                    inserted += 1

            conn.commit()

        return {
            "total_groups": len(groups),
            "inserted": inserted,
            "skipped": skipped,
        }

    def save_chat_message(self, message: ChatMessageRecord, conn: Optional[sqlite3.Connection] = None):
        """
        Persists a chat message in chat_messages and atomically creates or updates
        the corresponding single interaction_sessions record for (elder_id, session_id).
        """
        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.chat_messages.replace_one({"id": message.id}, message.model_dump(), upsert=True)

        now_iso = datetime.now(timezone.utc).isoformat()
        meta = message.metadata if isinstance(message.metadata, dict) else {}
        msg_type = meta.get("interaction_type")
        msg_source = meta.get("interaction_source")

        def _exec(active_conn: sqlite3.Connection) -> InteractionSession:
            active_conn.execute("""
                INSERT OR REPLACE INTO chat_messages 
                (id, elder_id, session_id, role, text, audio_url, timestamp, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                message.id,
                message.elder_id,
                message.session_id,
                message.role.value,
                message.text,
                message.audio_url,
                message.timestamp,
                json.dumps(meta),
            ))
            return self._upsert_session_from_messages_conn(
                conn=active_conn,
                elder_id=message.elder_id,
                session_id=message.session_id,
                fallback_start_time=message.timestamp,
                interaction_type=msg_type,
                interaction_source=msg_source,
                now_iso=now_iso,
            )

        if conn is not None:
            session_obj = _exec(conn)
        else:
            with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as local_conn:
                local_conn.execute("BEGIN IMMEDIATE")
                session_obj = _exec(local_conn)
                local_conn.commit()

        self._mirror_session_to_mongo(session_obj)

    def get_chat_history(self, elder_id: str, limit: int = 50) -> List[ChatMessageRecord]:
        """Retrieves latest chat history for an elder."""
        if self.using_mongo and self.mongo_db is not None:
            docs = list(self.mongo_db.chat_messages.find({"elder_id": elder_id}).sort("timestamp", -1).limit(limit))
            results = []
            for d in reversed(docs):
                d.pop("_id", None)
                results.append(ChatMessageRecord(**d))
            return results

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT * FROM chat_messages 
                WHERE elder_id = ? 
                ORDER BY timestamp DESC 
                LIMIT ?
            """, (elder_id, limit))
            rows = cursor.fetchall()
            results = []
            for r in reversed(rows):
                d = dict(r)
                d["metadata"] = json.loads(d.pop("metadata_json", "{}"))
                results.append(ChatMessageRecord(**d))
            return results

    get_chat_history_for_elder = get_chat_history

    # ==========================================================================
    # MEDICINES & SCHEDULES
    # ==========================================================================

    def save_medicine(self, medicine: Medicine):
        """Saves a prescribed medicine."""
        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.medicines.replace_one({"id": medicine.id}, medicine.model_dump(), upsert=True)

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            schedules_json = json.dumps([s.model_dump() for s in medicine.schedules])
            conn.execute("""
                INSERT OR REPLACE INTO medicines 
                (id, elder_id, name, dosage, schedules_json, instructions, is_active, prescribed_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                medicine.id,
                medicine.elder_id,
                medicine.name,
                medicine.dosage,
                schedules_json,
                medicine.instructions,
                1 if medicine.is_active else 0,
                medicine.prescribed_by,
                medicine.created_at,
                medicine.updated_at,
            ))
            conn.commit()

    def get_medicines(self, elder_id: str) -> List[Medicine]:
        """Retrieves active medicines for an elder."""
        if self.using_mongo and self.mongo_db is not None:
            docs = list(self.mongo_db.medicines.find({"elder_id": elder_id, "is_active": True}))
            res = []
            for d in docs:
                d.pop("_id", None)
                res.append(Medicine(**d))
            return res

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM medicines WHERE elder_id = ? AND is_active = 1", (elder_id,))
            res = []
            for r in cursor.fetchall():
                d = dict(r)
                d["schedules"] = json.loads(d.pop("schedules_json", "[]"))
                d["is_active"] = bool(d["is_active"])
                res.append(Medicine(**d))
            return res

    def get_medicine(self, med_id: str, elder_id: Optional[str] = None) -> Optional[Medicine]:
        """Retrieves a single medicine by ID."""
        if self.using_mongo and self.mongo_db is not None:
            query = {"id": med_id}
            if elder_id:
                query["elder_id"] = elder_id
            doc = self.mongo_db.medicines.find_one(query)
            if doc:
                doc.pop("_id", None)
                return Medicine(**doc)
            return None

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            if elder_id:
                cursor = conn.execute("SELECT * FROM medicines WHERE id = ? AND elder_id = ?", (med_id, elder_id))
            else:
                cursor = conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,))
            r = cursor.fetchone()
            if not r:
                return None
            d = dict(r)
            d["schedules"] = json.loads(d.pop("schedules_json", "[]"))
            d["is_active"] = bool(d["is_active"])
            return Medicine(**d)

    def delete_medicine(self, med_id: str, elder_id: Optional[str] = None) -> bool:
        """Deletes a medicine by ID."""
        if self.using_mongo and self.mongo_db is not None:
            query = {"id": med_id}
            if elder_id:
                query["elder_id"] = elder_id
            self.mongo_db.medicines.delete_one(query)

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            if elder_id:
                cursor = conn.execute("DELETE FROM medicines WHERE id = ? AND elder_id = ?", (med_id, elder_id))
            else:
                cursor = conn.execute("DELETE FROM medicines WHERE id = ?", (med_id,))
            conn.commit()
            return cursor.rowcount > 0

    # ==========================================================================
    # DUPLICATE-SAFE SYNCHRONIZATION PIPELINE
    # ==========================================================================

    def process_sync_batch(self, elder_id: str, operations: List[SyncOperation]) -> SyncBatchResponse:
        """
        Processes client offline sync queue idempotently.
        Ensures each operation is applied exactly once via operation_id audit check.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        synced_ids = []
        rejected = []

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row

            for op in operations:
                # 1. Scope check: elder must own this operation
                if op.elder_id != elder_id:
                    rejected.append({"operation_id": op.operation_id, "reason": "elder_id mismatch"})
                    continue

                # 2. Check duplicate / idempotency
                cursor = conn.execute("SELECT operation_id FROM sync_audit WHERE operation_id = ?", (op.operation_id,))
                if cursor.fetchone():
                    # Already processed successfully
                    synced_ids.append(op.operation_id)
                    continue

                # 3. Apply operation by action type
                try:
                    if op.action.value == "insert_message":
                        data = op.data
                        raw_role = str(data.get("role", "user")).strip().lower()
                        if raw_role == "model":
                            raw_role = "assistant"
                        msg = ChatMessageRecord(
                            id=op.entity_id,
                            elder_id=elder_id,
                            session_id=data.get("session_id", "default_session"),
                            role=raw_role,
                            text=data.get("text", ""),
                            audio_url=data.get("audio_url"),
                            timestamp=op.client_timestamp,
                            metadata=data.get("metadata") if isinstance(data.get("metadata"), dict) else {},
                        )
                        self.save_chat_message(msg, conn=conn)

                    elif op.action.value == "start_session":
                        data = op.data
                        self.start_interaction_session(
                            elder_id=elder_id,
                            session_id=data.get("session_id") or op.entity_id,
                            start_time=data.get("start_time") or op.client_timestamp,
                            interaction_type=data.get("interaction_type"),
                            interaction_source=data.get("interaction_source"),
                            conn=conn,
                        )

                    elif op.action.value == "end_session":
                        data = op.data
                        self.end_interaction_session(
                            elder_id=elder_id,
                            session_id=data.get("session_id") or op.entity_id,
                            end_time=data.get("end_time") or op.client_timestamp,
                            status=data.get("status", SessionStatus.COMPLETED.value),
                            conn=conn,
                        )

                    elif op.action.value == "log_medication":
                        data = op.data
                        log = MedicationLog(
                            id=op.entity_id,
                            elder_id=elder_id,
                            medicine_id=data.get("medicine_id", "unknown"),
                            medicine_name=data.get("medicine_name", "Medicine"),
                            scheduled_time=data.get("scheduled_time", now_iso),
                            taken_status=data.get("taken_status", "taken"),
                            taken_at=data.get("taken_at", now_iso),
                            notes=data.get("notes"),
                        )
                        conn.execute("""
                            INSERT OR REPLACE INTO medication_logs 
                            (id, elder_id, medicine_id, medicine_name, scheduled_time, taken_status, taken_at, notes, timestamp)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            log.id, log.elder_id, log.medicine_id, log.medicine_name,
                            log.scheduled_time, log.taken_status, log.taken_at, log.notes, log.timestamp
                        ))

                    elif op.action.value == "log_health_diary":
                        data = op.data
                        conn.execute("""
                            INSERT OR REPLACE INTO health_diary 
                            (id, elder_id, date, mood_rating, sleep_quality, pain_level, notes, recorded_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            op.entity_id,
                            elder_id,
                            data.get("date", now_iso[:10]),
                            data.get("mood_rating"),
                            data.get("sleep_quality"),
                            data.get("pain_level"),
                            data.get("notes"),
                            op.client_timestamp,
                        ))

                    elif op.action.value == "update_profile":
                        self.update_elder_profile(elder_id, op.data, conn=conn)

                    elif op.action.value == "update_caregiver":
                        self.update_elder_caregiver(elder_id, op.data, conn=conn)

                    elif op.action.value == "log_reminder_history":
                        data = op.data
                        item = MedicationReminderHistoryItem(
                            reminder_id=op.entity_id,
                            user_id=elder_id,
                            medication_id=data.get("medication_id", "unknown"),
                            medicine_name=data.get("medicine_name", "Medicine"),
                            dosage=data.get("dosage", ""),
                            scheduled_datetime=data.get("scheduled_datetime", now_iso),
                            notification_delivered_at=data.get("notification_delivered_at"),
                            acknowledged_at=data.get("acknowledged_at"),
                            reminder_message=data.get("reminder_message", ""),
                            delivery_status=data.get("delivery_status", "pending"),
                            adherence_status=data.get("adherence_status", "not_acknowledged"),
                            created_at=data.get("created_at", now_iso),
                            updated_at=now_iso,
                        )
                        self.save_reminder_history(item)

                    elif op.action.value == "acknowledge_reminder":
                        data = op.data
                        self.acknowledge_reminder_history(
                            reminder_id=op.entity_id,
                            adherence_status=data.get("adherence_status", "taken"),
                            ack_at=data.get("acknowledged_at", now_iso),
                            notes=data.get("notes"),
                        )

                    # 4. Audit log the processed operation
                    conn.execute("""
                        INSERT INTO sync_audit (operation_id, elder_id, action, entity_id, client_timestamp, server_timestamp)
                        VALUES (?, ?, ?, ?, ?, ?)
                    """, (op.operation_id, elder_id, op.action.value, op.entity_id, op.client_timestamp, now_iso))

                    conn.commit()
                    synced_ids.append(op.operation_id)

                except Exception as ex:
                    logger.error(f"Error processing sync operation {op.operation_id}: {ex}")
                    rejected.append({"operation_id": op.operation_id, "reason": str(ex)})

        return SyncBatchResponse(
            elder_id=elder_id,
            processed_count=len(synced_ids),
            synced_operations=synced_ids,
            rejected_operations=rejected,
            server_time=now_iso,
        )

    # ==========================================================================
    # CAREGIVER ACCOUNTS & AUTHORIZATION
    # ==========================================================================

    def save_caregiver(self, caregiver: CaregiverInDB) -> CaregiverProfile:
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO caregivers 
                (caregiver_id, email, hashed_password, name, phone, role, created_at, updated_at, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                caregiver.caregiver_id,
                caregiver.email.strip().lower(),
                caregiver.hashed_password,
                caregiver.name.strip(),
                caregiver.phone,
                caregiver.role,
                caregiver.created_at,
                caregiver.updated_at,
                1 if caregiver.is_active else 0,
            ))
            conn.commit()

        return CaregiverProfile(
            caregiver_id=caregiver.caregiver_id,
            email=caregiver.email,
            name=caregiver.name,
            phone=caregiver.phone,
            role=caregiver.role,
            created_at=caregiver.created_at,
            updated_at=caregiver.updated_at,
            is_active=caregiver.is_active,
        )

    def get_caregiver_by_email(self, email: str) -> Optional[CaregiverInDB]:
        clean_email = email.strip().lower()
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM caregivers WHERE email = ?", (clean_email,))
            row = cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            data["is_active"] = bool(data["is_active"])
            return CaregiverInDB(**data)

    def get_caregiver_by_id(self, caregiver_id: str) -> Optional[CaregiverProfile]:
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM caregivers WHERE caregiver_id = ?", (caregiver_id,))
            row = cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            data.pop("hashed_password", None)
            data["is_active"] = bool(data["is_active"])
            return CaregiverProfile(**data)

    def link_caregiver_to_elder(self, caregiver_id: str, elder_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO caregiver_elder_links (caregiver_id, elder_id, linked_at)
                VALUES (?, ?, ?)
            """, (caregiver_id, elder_id, now_iso))
            conn.commit()
            return True

    def get_elders_for_caregiver(self, caregiver_id: str) -> List[ElderProfile]:
        """Returns only the elders authorized for / linked to this caregiver."""
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT e.* FROM elders e
                JOIN caregiver_elder_links l ON e.elder_id = l.elder_id
                WHERE l.caregiver_id = ? AND e.is_active = 1
                ORDER BY e.name ASC
            """, (caregiver_id,))
            rows = cursor.fetchall()
            
            if not rows:
                c_cursor = conn.execute("SELECT name FROM caregivers WHERE caregiver_id = ?", (caregiver_id,))
                c_row = c_cursor.fetchone()
                if c_row and c_row["name"]:
                    c_name = c_row["name"].strip()
                    cursor = conn.execute("""
                        SELECT * FROM elders
                        WHERE (caregiver_name LIKE ? OR caregiver_name = ?) AND is_active = 1
                    """, (f"%{c_name}%", c_name))
                    rows = cursor.fetchall()
                    for r in rows:
                        now_iso = datetime.now(timezone.utc).isoformat()
                        conn.execute("""
                            INSERT OR IGNORE INTO caregiver_elder_links (caregiver_id, elder_id, linked_at)
                            VALUES (?, ?, ?)
                        """, (caregiver_id, r["elder_id"], now_iso))
                    conn.commit()

            res = []
            for r in rows:
                d = dict(r)
                d.pop("hashed_password", None)
                d["is_active"] = bool(d["is_active"])
                res.append(ElderProfile(**d))
            return res

    def is_caregiver_authorized_for_elder(self, caregiver_id: str, elder_id: str) -> bool:
        """Checks if the caregiver is authorized to access the specific elder's records."""
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            cursor = conn.execute("""
                SELECT 1 FROM caregiver_elder_links
                WHERE caregiver_id = ? AND elder_id = ?
            """, (caregiver_id, elder_id))
            if cursor.fetchone():
                return True
            cursor = conn.execute("""
                SELECT e.elder_id FROM elders e
                JOIN caregivers c ON c.caregiver_id = ?
                WHERE e.elder_id = ? AND (e.caregiver_name LIKE '%' || c.name || '%' OR e.caregiver_name = c.name)
            """, (caregiver_id, elder_id))
            if cursor.fetchone():
                return True
            return False

    # ==========================================================================
    # MEDICATION LOGS, REMINDERS & HEALTH DIARY
    # ==========================================================================

    def get_medication_logs(self, elder_id: str, limit: int = 50) -> List[MedicationLog]:
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT * FROM medication_logs
                WHERE elder_id = ?
                ORDER BY timestamp DESC
                LIMIT ?
            """, (elder_id, limit))
            res = []
            for r in cursor.fetchall():
                res.append(MedicationLog(**dict(r)))
            return res

    def save_medication_log(self, log: MedicationLog):
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO medication_logs
                (id, elder_id, medicine_id, medicine_name, scheduled_time, taken_status, taken_at, notes, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                log.id, log.elder_id, log.medicine_id, log.medicine_name,
                log.scheduled_time, log.taken_status, log.taken_at, log.notes, log.timestamp
            ))
            conn.commit()

    def get_health_diary(self, elder_id: str, limit: int = 30) -> List[HealthDiaryEntry]:
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT * FROM health_diary
                WHERE elder_id = ?
                ORDER BY date DESC, recorded_at DESC
                LIMIT ?
            """, (elder_id, limit))
            res = []
            for r in cursor.fetchall():
                res.append(HealthDiaryEntry(**dict(r)))
            return res

    def save_health_diary(self, entry: HealthDiaryEntry):
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO health_diary
                (id, elder_id, date, mood_rating, sleep_quality, pain_level, notes, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                entry.id, entry.elder_id, entry.date, entry.mood_rating,
                entry.sleep_quality, entry.pain_level, entry.notes, entry.recorded_at
            ))
            conn.commit()

    def get_reminders(self, elder_id: str) -> List[Dict[str, Any]]:
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT * FROM reminders
                WHERE elder_id = ?
                ORDER BY time ASC
            """, (elder_id,))
            res = []
            for r in cursor.fetchall():
                d = dict(r)
                d["done"] = bool(d["done"])
                res.append(d)
            return res

    def save_reminder(self, elder_id: str, title: str, time: str, type: str = "Supplement", dose: str = "", reminder_id: Optional[str] = None) -> Dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        r_id = reminder_id or f"rem_{int(datetime.now(timezone.utc).timestamp()*1000)}"
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO reminders
                (id, elder_id, title, time, type, dose, done, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
            """, (r_id, elder_id, title, time, type, dose, now_iso, now_iso))
            conn.commit()
        return {
            "id": r_id,
            "elder_id": elder_id,
            "title": title,
            "time": time,
            "type": type,
            "dose": dose,
            "done": False,
            "created_at": now_iso,
            "updated_at": now_iso,
        }

    def toggle_reminder(self, elder_id: str, reminder_id: str) -> Optional[Dict[str, Any]]:
        now_iso = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM reminders WHERE id = ? AND elder_id = ?", (reminder_id, elder_id))
            row = cursor.fetchone()
            if not row:
                return None
            current_done = bool(row["done"])
            new_done = not current_done
            conn.execute("UPDATE reminders SET done = ?, updated_at = ? WHERE id = ?", (1 if new_done else 0, now_iso, reminder_id))
            conn.commit()
            d = dict(row)
            d["done"] = new_done
            d["updated_at"] = now_iso
            return d

    def delete_reminder(self, elder_id: str, reminder_id: str) -> bool:
        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.reminders.delete_one({"id": reminder_id, "elder_id": elder_id})

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            cursor = conn.execute("DELETE FROM reminders WHERE id = ? AND elder_id = ?", (reminder_id, elder_id))
            conn.commit()
            return cursor.rowcount > 0

    # ==========================================================================
    # MEDICATION REMINDER HISTORY
    # ==========================================================================

    def save_reminder_history(self, item: MedicationReminderHistoryItem):
        """Saves or updates a medication reminder history record."""
        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.medication_reminder_history.replace_one(
                {"reminder_id": item.reminder_id},
                item.model_dump(),
                upsert=True
            )

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO medication_reminder_history
                (reminder_id, user_id, medication_id, medicine_name, dosage, scheduled_datetime,
                 notification_delivered_at, acknowledged_at, reminder_message, delivery_status,
                 adherence_status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                item.reminder_id,
                item.user_id,
                item.medication_id,
                item.medicine_name,
                item.dosage,
                item.scheduled_datetime,
                item.notification_delivered_at,
                item.acknowledged_at,
                item.reminder_message,
                item.delivery_status,
                item.adherence_status,
                item.created_at,
                item.updated_at,
            ))
            conn.commit()

    def get_reminder_history(self, user_id: str, limit: int = 50) -> List[MedicationReminderHistoryItem]:
        """Retrieves medication reminder history records for a user/elder ordered by scheduled_datetime desc."""
        if self.using_mongo and self.mongo_db is not None:
            docs = list(self.mongo_db.medication_reminder_history.find({"user_id": user_id}).sort("scheduled_datetime", -1).limit(limit))
            res = []
            for d in docs:
                d.pop("_id", None)
                res.append(MedicationReminderHistoryItem(**d))
            return res

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT * FROM medication_reminder_history
                WHERE user_id = ?
                ORDER BY scheduled_datetime DESC
                LIMIT ?
            """, (user_id, limit))
            res = []
            for r in cursor.fetchall():
                res.append(MedicationReminderHistoryItem(**dict(r)))
            return res

    def get_reminder_history_by_id(self, reminder_id: str) -> Optional[MedicationReminderHistoryItem]:
        """Retrieves a single reminder history item by reminder_id."""
        if self.using_mongo and self.mongo_db is not None:
            doc = self.mongo_db.medication_reminder_history.find_one({"reminder_id": reminder_id})
            if doc:
                doc.pop("_id", None)
                return MedicationReminderHistoryItem(**doc)
            return None

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT * FROM medication_reminder_history
                WHERE reminder_id = ?
            """, (reminder_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return MedicationReminderHistoryItem(**dict(row))

    def update_reminder_delivery_status(
        self,
        reminder_id: str,
        status: Optional[str] = None,
        delivered_at: Optional[str] = None,
        delivery_status: Optional[str] = None,
    ) -> bool:
        """Updates delivery status of a reminder instance."""
        new_status = delivery_status or status or "delivered"
        now_iso = delivered_at or datetime.now(timezone.utc).isoformat()
        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.medication_reminder_history.update_one(
                {"reminder_id": reminder_id},
                {"$set": {"delivery_status": new_status, "notification_delivered_at": now_iso, "updated_at": now_iso}}
            )

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                UPDATE medication_reminder_history
                SET delivery_status = ?, notification_delivered_at = ?, updated_at = ?
                WHERE reminder_id = ?
            """, (new_status, now_iso, now_iso, reminder_id))
            conn.commit()
        return True

    def acknowledge_reminder_history(
        self,
        reminder_id: str,
        adherence_status: str,
        ack_at: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> Optional[MedicationReminderHistoryItem]:
        """Updates adherence response of a reminder and records in medication logs."""
        now_iso = ack_at or datetime.now(timezone.utc).isoformat()
        existing = self.get_reminder_history_by_id(reminder_id)
        if not existing:
            return None

        updated_item = MedicationReminderHistoryItem(
            reminder_id=existing.reminder_id,
            user_id=existing.user_id,
            medication_id=existing.medication_id,
            medicine_name=existing.medicine_name,
            dosage=existing.dosage,
            scheduled_datetime=existing.scheduled_datetime,
            notification_delivered_at=existing.notification_delivered_at or now_iso,
            acknowledged_at=now_iso,
            reminder_message=existing.reminder_message,
            delivery_status=existing.delivery_status if existing.delivery_status != "pending" else "delivered",
            adherence_status=adherence_status,
            created_at=existing.created_at,
            updated_at=now_iso,
        )
        self.save_reminder_history(updated_item)

        # Also append/record in medication_logs table for caregiver tracking
        log_id = f"log_{existing.user_id}_{int(datetime.now(timezone.utc).timestamp()*1000)}"
        med_log = MedicationLog(
            id=log_id,
            elder_id=existing.user_id,
            medicine_id=existing.medication_id,
            medicine_name=existing.medicine_name,
            scheduled_time=existing.scheduled_datetime,
            taken_status=adherence_status,
            taken_at=now_iso if adherence_status == "taken" else None,
            notes=notes or f"Reminder {reminder_id} acknowledged as {adherence_status}",
            timestamp=now_iso,
        )
        self.save_medication_log(med_log)
        return updated_item

    # ==========================================================================
    # EMERGENCY SOS ALERTS
    # ==========================================================================

    def _row_to_emergency_alert(self, r: sqlite3.Row) -> EmergencyAlert:
        d = dict(r)
        loc = None
        lat = d.pop("location_latitude", None)
        lon = d.pop("location_longitude", None)
        addr = d.pop("location_address", None)
        acc = d.pop("location_accuracy", None)
        if lat is not None or lon is not None or addr is not None:
            loc = EmergencyLocation(latitude=lat, longitude=lon, address=addr, accuracy=acc)
        d["location"] = loc
        return EmergencyAlert(**d)

    def save_emergency_alert(self, alert: EmergencyAlert) -> EmergencyAlert:
        """Saves an emergency alert to SQLite and MongoDB."""
        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.emergency_alerts.replace_one({"id": alert.id}, alert.model_dump(), upsert=True)

        lat = alert.location.latitude if alert.location else None
        lon = alert.location.longitude if alert.location else None
        addr = alert.location.address if alert.location else None
        acc = alert.location.accuracy if alert.location else None

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO emergency_alerts
                (id, elder_id, elder_name, status, timestamp, location_latitude, location_longitude, location_address,
                 location_accuracy, emergency_contact, caregiver_name, caregiver_phone, notes,
                 acknowledged_by, acknowledged_at, resolved_by, resolved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                alert.id,
                alert.elder_id,
                alert.elder_name,
                alert.status.value if hasattr(alert.status, "value") else str(alert.status),
                alert.timestamp,
                lat,
                lon,
                addr,
                acc,
                alert.emergency_contact,
                alert.caregiver_name,
                alert.caregiver_phone,
                alert.notes,
                alert.acknowledged_by,
                alert.acknowledged_at,
                alert.resolved_by,
                alert.resolved_at,
            ))
            conn.commit()
        return alert

    def get_emergency_alert(self, alert_id: str) -> Optional[EmergencyAlert]:
        """Retrieves an emergency alert by ID."""
        if self.using_mongo and self.mongo_db is not None:
            doc = self.mongo_db.emergency_alerts.find_one({"id": alert_id})
            if doc:
                doc.pop("_id", None)
                return EmergencyAlert(**doc)

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM emergency_alerts WHERE id = ?", (alert_id,))
            row = cursor.fetchone()
            if row:
                return self._row_to_emergency_alert(row)
        return None

    def get_active_emergency_alert_for_elder(self, elder_id: str, cooldown_seconds: int = 60) -> Optional[EmergencyAlert]:
        """Returns the most recent active or acknowledged emergency alert for an elder within cooldown window."""
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT * FROM emergency_alerts
                WHERE elder_id = ? AND status IN ('active', 'acknowledged')
                ORDER BY timestamp DESC
                LIMIT 1
            """, (elder_id,))
            row = cursor.fetchone()
            if not row:
                return None
            alert = self._row_to_emergency_alert(row)
            try:
                alert_time = datetime.fromisoformat(alert.timestamp.replace("Z", "+00:00"))
                now = datetime.now(timezone.utc)
                diff = (now - alert_time).total_seconds()
                if 0 <= diff <= cooldown_seconds:
                    return alert
            except Exception:
                pass
            return None

    def list_emergency_alerts_for_elder(self, elder_id: str, limit: int = 20) -> List[EmergencyAlert]:
        """Lists emergency alerts for a specific elder ordered by newest first."""
        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT * FROM emergency_alerts
                WHERE elder_id = ?
                ORDER BY timestamp DESC
                LIMIT ?
            """, (elder_id, limit))
            return [self._row_to_emergency_alert(r) for r in cursor.fetchall()]

    def list_emergency_alerts_for_caregiver(self, caregiver_id: str, status: Optional[str] = None, limit: int = 50) -> List[EmergencyAlert]:
        """Lists emergency alerts for all elders linked to this caregiver."""
        elders = self.get_elders_for_caregiver(caregiver_id)
        if not elders:
            return []
        elder_ids = [e.elder_id for e in elders]
        placeholders = ",".join(["?"] * len(elder_ids))
        query = f"SELECT * FROM emergency_alerts WHERE elder_id IN ({placeholders})"
        params = list(elder_ids)
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(query, params)
            return [self._row_to_emergency_alert(r) for r in cursor.fetchall()]

    def update_emergency_alert_status(self, alert_id: str, status: str, user_name: str = "", notes: Optional[str] = None) -> Optional[EmergencyAlert]:
        """Updates alert status to 'acknowledged', 'resolved', or 'cancelled'."""
        alert = self.get_emergency_alert(alert_id)
        if not alert:
            return None
        now_iso = datetime.now(timezone.utc).isoformat()
        ack_by = alert.acknowledged_by
        ack_at = alert.acknowledged_at
        res_by = alert.resolved_by
        res_at = alert.resolved_at
        cur_notes = alert.notes or ""

        if status == "acknowledged":
            ack_by = user_name or "Caregiver"
            ack_at = now_iso
            if notes:
                cur_notes = f"{cur_notes}\n[Ack Note]: {notes}".strip()
        elif status == "resolved":
            res_by = user_name or "Caregiver"
            res_at = now_iso
            if notes:
                cur_notes = f"{cur_notes}\n[Resolution]: {notes}".strip()
        elif status == "cancelled":
            if notes:
                cur_notes = f"{cur_notes}\n[Cancelled]: {notes}".strip()

        with sqlite3.connect(str(self.sqlite_path), timeout=15.0) as conn:
            conn.execute("""
                UPDATE emergency_alerts
                SET status = ?, notes = ?, acknowledged_by = ?, acknowledged_at = ?, resolved_by = ?, resolved_at = ?
                WHERE id = ?
            """, (status, cur_notes, ack_by, ack_at, res_by, res_at, alert_id))
            conn.commit()

        if self.using_mongo and self.mongo_db is not None:
            self.mongo_db.emergency_alerts.update_one(
                {"id": alert_id},
                {"$set": {
                    "status": status,
                    "notes": cur_notes,
                    "acknowledged_by": ack_by,
                    "acknowledged_at": ack_at,
                    "resolved_by": res_by,
                    "resolved_at": res_at,
                }}
            )

        return self.get_emergency_alert(alert_id)


_global_central_db: Optional[CentralDatabase] = None


def get_central_db() -> CentralDatabase:
    """Returns singleton central database instance."""
    global _global_central_db
    if _global_central_db is None:
        _global_central_db = CentralDatabase()
    return _global_central_db
