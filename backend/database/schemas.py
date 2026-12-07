"""
Central Database Schemas & Pydantic Models for ElderCare Copilot.
Covers:
1. Elder profiles & account references
2. Conversation sessions & individual chat messages
3. Sentiment analysis records
4. Medicines, prescribed dosages, schedules, and medication logs
5. Health diary entries
6. Proactive care check-ins and reminder records
7. Pending synchronization operations
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field, field_validator


# ==============================================================================
# 1. ELDER PROFILES & ACCOUNT REFERENCES
# ==============================================================================

class PreferredLanguage(str, Enum):
    MALAYALAM = "ml"
    ENGLISH = "en"
    MIXED = "mixed"


class Gender(str, Enum):
    MALE = "male"
    FEMALE = "female"
    OTHER = "other"
    PREFER_NOT_TO_SAY = "prefer_not_to_say"


class ElderProfileBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="Full or display name of the elder")
    login_identifier: str = Field(..., min_length=3, max_length=50, description="Username or phone number")
    preferred_language: PreferredLanguage = Field(default=PreferredLanguage.MALAYALAM)
    gender: Optional[str] = Field(default=None, description="'male', 'female', 'other', 'prefer_not_to_say', or None if unset")
    date_of_birth: Optional[str] = Field(default=None, description="YYYY-MM-DD or date string")
    age: Optional[int] = Field(default=None, ge=0, le=140, description="Calculated or stated age")
    phone_number: Optional[str] = Field(default=None, description="Primary contact phone number")
    address: Optional[str] = Field(default=None, description="Residential or care home address")
    emergency_contact: Optional[str] = Field(default=None, description="Optional primary emergency phone number")
    caregiver_name: Optional[str] = Field(default=None, description="Name of the linked caregiver if known")
    caregiver_relationship: Optional[str] = Field(default=None, description="Relationship of caregiver to elder")
    caregiver_phone: Optional[str] = Field(default=None, description="Contact phone of the caregiver")
    caregiver_email: Optional[str] = Field(default=None, description="Contact email of the caregiver")


class ElderProfileUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    gender: Optional[str] = Field(default=None, description="'male', 'female', 'other', 'prefer_not_to_say', or empty to clear")
    date_of_birth: Optional[str] = None
    age: Optional[int] = Field(default=None, ge=0, le=140)
    phone_number: Optional[str] = None
    preferred_language: Optional[PreferredLanguage] = None
    address: Optional[str] = None
    emergency_contact: Optional[str] = None


class CaregiverDetailsUpdateRequest(BaseModel):
    caregiver_name: Optional[str] = Field(default=None, max_length=100)
    caregiver_relationship: Optional[str] = Field(default=None, max_length=100)
    caregiver_phone: Optional[str] = Field(default=None, max_length=30)
    caregiver_email: Optional[str] = Field(default=None, max_length=100)
    emergency_contact: Optional[str] = Field(default=None, max_length=30)


class ElderSignupRequest(ElderProfileBase):
    password: str = Field(..., min_length=4, description="Elder's account password (hashed before storage)")


class ElderLoginRequest(BaseModel):
    login_identifier: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class ElderProfile(ElderProfileBase):
    elder_id: str = Field(..., description="Unique immutable elder identifier (e.g., elder_2026_a1b2c3)")
    caregiver_linking_code: str = Field(..., description="Unique code for caregiver account linking (e.g., CARE-9842)")
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    is_active: bool = True


class ElderInDB(ElderProfile):
    hashed_password: str = Field(..., description="Salted bcrypt/PBKDF2 password hash")


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    elder: ElderProfile
    expires_in_days: int = 30


# ==============================================================================
# 2. CONVERSATION SESSIONS & INDIVIDUAL CHAT MESSAGES
# ==============================================================================

class MessageRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


class ChatMessageRecord(BaseModel):
    id: str = Field(..., description="Client or server UUID")
    elder_id: str
    session_id: str
    role: MessageRole
    text: str
    audio_url: Optional[str] = None
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ConversationSession(BaseModel):
    session_id: str
    elder_id: str
    start_time: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    end_time: Optional[str] = None
    message_count: int = 0
    dominant_sentiment: Optional[str] = None
    dominant_emotion: Optional[str] = None
    summary_notes: Optional[str] = None


class InteractionType(str, Enum):
    USER_INITIATED = "user_initiated"
    SYSTEM_INITIATED = "system_initiated"


class InteractionSource(str, Enum):
    VOICE = "voice"
    TEXT = "text"
    OCR = "ocr"
    PROACTIVE_REMINDER = "proactive_reminder"
    PROACTIVE_CHECKIN = "proactive_checkin"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class SessionStatus(str, Enum):
    ACTIVE = "active"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    INCOMPLETE = "incomplete"


class InteractionSession(BaseModel):
    id: Optional[int] = None
    session_id: str
    elder_id: str
    start_time: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    end_time: Optional[str] = None
    duration: Optional[float] = None
    message_count: int = 0
    user_message_count: int = 0
    assistant_message_count: int = 0
    interaction_type: str = InteractionType.USER_INITIATED.value
    interaction_source: str = InteractionSource.UNKNOWN.value
    status: str = SessionStatus.ACTIVE.value
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class StartSessionRequest(BaseModel):
    elder_id: Optional[str] = None
    session_id: str = Field(..., min_length=1)
    start_time: Optional[str] = None
    interaction_type: Optional[str] = InteractionType.USER_INITIATED.value
    interaction_source: Optional[str] = InteractionSource.UNKNOWN.value


class EndSessionRequest(BaseModel):
    elder_id: Optional[str] = None
    session_id: str = Field(..., min_length=1)
    end_time: Optional[str] = None
    status: Optional[str] = SessionStatus.COMPLETED.value


# ==============================================================================
# 3. SENTIMENT ANALYSIS RECORDS
# ==============================================================================

class SentimentRecord(BaseModel):
    id: str
    elder_id: str
    session_id: str
    text: str
    language: str = "malayalam"
    sentiment: str  # positive, neutral, negative, mixed
    emotion: str    # happy, sad, lonely, anxious, calm, frustrated
    confidence: float
    explanation: str
    request_hash: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    medical_disclaimer: str = (
        "Sentiment and emotional analysis is provided for companionship and wellbeing awareness "
        "only and is NOT a medical, psychiatric, or clinical diagnosis."
    )


# ==============================================================================
# 4. MEDICINES & MEDICATION LOGS
# ==============================================================================

class MedicationDosageSchedule(BaseModel):
    time_of_day: Optional[str] = Field(default="08:00 AM", description="e.g. '08:00 AM', 'After Breakfast'")
    dose: Optional[str] = Field(default="1 dose", description="e.g. '1 tablet', '5 ml'")
    time: Optional[str] = None
    meal_relation: Optional[str] = None
    special_instructions: Optional[str] = Field(default=None, description="e.g. 'Take with water before food'")


class Medicine(BaseModel):
    id: str
    elder_id: str
    name: str = Field(..., description="Brand or generic medicine name (e.g. Paracetamol, Metformin)")
    dosage: str = Field(..., description="Strength, e.g. 500mg")
    schedules: List[MedicationDosageSchedule] = Field(default_factory=list)
    instructions: Optional[str] = None
    is_active: bool = True
    prescribed_by: Optional[str] = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @field_validator("schedules", mode="before")
    @classmethod
    def ensure_schedules_list(cls, v):
        if v is None:
            return []
        return v


class MedicationLog(BaseModel):
    id: str
    elder_id: str
    medicine_id: str
    medicine_name: str
    scheduled_time: str
    taken_status: str = Field(..., description="'taken', 'missed', 'snoozed', 'skipped'")
    taken_at: Optional[str] = None
    notes: Optional[str] = None
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class DeliveryStatus(str, Enum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


class AdherenceStatus(str, Enum):
    NOT_ACKNOWLEDGED = "not_acknowledged"
    TAKEN = "taken"
    NOT_TAKEN = "not_taken"
    POSTPONED = "postponed"
    UNKNOWN = "unknown"


class MedicationReminderHistoryItem(BaseModel):
    reminder_id: str
    user_id: str
    medication_id: str
    medicine_name: str
    dosage: str
    scheduled_datetime: str
    notification_delivered_at: Optional[str] = None
    acknowledged_at: Optional[str] = None
    reminder_message: str
    delivery_status: str = Field(default="pending", description="'pending', 'delivered', 'failed'")
    adherence_status: str = Field(default="not_acknowledged", description="'not_acknowledged', 'taken', 'not_taken', 'postponed', 'unknown'")
    scheduled_time: Optional[str] = None
    snooze_count: int = 0
    snooze_minutes: Optional[int] = None
    snooze_until: Optional[str] = None
    parent_reminder_id: Optional[str] = None
    medicines_json: Optional[str] = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class CreateReminderRequest(BaseModel):
    reminder_id: Optional[str] = None
    user_id: str
    medication_id: str
    medicine_name: str
    dosage: str
    scheduled_datetime: str
    reminder_message: Optional[str] = None
    delivery_status: str = "pending"
    scheduled_time: Optional[str] = None
    parent_reminder_id: Optional[str] = None


class AcknowledgeReminderRequest(BaseModel):
    adherence_status: str = Field(..., description="'taken', 'not_taken', 'postponed', 'remind_later'")
    acknowledged_at: Optional[str] = None
    notes: Optional[str] = None
    snooze_minutes: Optional[int] = None


class GenerateReminderMessageRequest(BaseModel):
    medicine_name: Optional[str] = "മരുന്ന്"
    dosage: Optional[str] = ""
    scheduled_time: str
    elder_salutation: Optional[str] = "അമ്മേ"
    medicines: Optional[List[Dict[str, Any]]] = None


# ==============================================================================
# 5. HEALTH DIARY ENTRIES
# ==============================================================================

class HealthDiaryEntry(BaseModel):
    id: str
    elder_id: str
    date: str = Field(..., description="YYYY-MM-DD")
    mood_rating: Optional[int] = Field(default=None, ge=1, le=5, description="1 to 5 scale")
    sleep_quality: Optional[str] = Field(default=None, description="'good', 'restless', 'poor', or descriptive")
    pain_level: Optional[int] = Field(default=None, ge=0, le=10, description="0 (none) to 10 (severe)")
    bp_systolic: Optional[int] = Field(default=None, ge=50, le=260, description="Systolic blood pressure (mmHg)")
    bp_diastolic: Optional[int] = Field(default=None, ge=30, le=160, description="Diastolic blood pressure (mmHg)")
    blood_sugar: Optional[float] = Field(default=None, ge=20, le=600, description="Blood glucose reading (mg/dL)")
    blood_sugar_context: Optional[str] = Field(default=None, description="'fasting', 'post_meal', or 'random'")
    water_intake_glasses: Optional[float] = Field(default=None, gt=0, le=40, description="Water intake in glasses")
    water_intake_ml: Optional[int] = Field(default=None, gt=0, le=10000, description="Water intake in milliliters")
    sleep_hours: Optional[float] = Field(default=None, gt=0, le=24, description="Sleep duration in hours")
    activity_steps: Optional[int] = Field(default=None, ge=0, le=100000, description="Physical activity step count")
    activity_summary: Optional[str] = Field(default=None, description="Physical activity description, e.g. '20 min walk'")
    meal_info: Optional[str] = Field(default=None, description="Reported meal or nutrition details")
    notes: Optional[str] = None
    source: str = Field(default="caregiver", description="'conversation', 'caregiver', or 'sync'")
    source_message_id: Optional[str] = None
    entry_hash: Optional[str] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    recorded_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: Optional[str] = None


# ==============================================================================
# 6. PROACTIVE CARE CHECK-INS & REMINDER RECORDS
# ==============================================================================

class CareCheckinRecord(BaseModel):
    id: str
    elder_id: str
    session_id: Optional[str] = None
    checkin_type: str = Field(..., description="'hydration', 'mobility', 'meal', 'mood', 'routine', 'personalized_checkin'")
    period_key: Optional[str] = None
    slot_index: Optional[int] = None
    prompt_text: str = Field(..., description="Spoken prompt in Malayalam/English")
    audio_url: Optional[str] = None
    elder_response: Optional[str] = None
    status: str = Field(default="pending", description="'pending', 'awaiting_response', 'responded', 'completed', 'dismissed', 'superseded'")
    scheduled_for: str
    initiated_at: Optional[str] = None
    delivered_to_client: bool = False
    exchange_count: int = 0
    completed_at: Optional[str] = None


# ==============================================================================
# 7. PENDING SYNCHRONIZATION OPERATIONS
# ==============================================================================

class SyncActionType(str, Enum):
    INSERT_MESSAGE = "insert_message"
    LOG_MEDICATION = "log_medication"
    LOG_HEALTH_DIARY = "log_health_diary"
    UPDATE_PROFILE = "update_profile"
    UPDATE_CAREGIVER = "update_caregiver"
    LOG_REMINDER_HISTORY = "log_reminder_history"
    ACKNOWLEDGE_REMINDER = "acknowledge_reminder"
    START_SESSION = "start_session"
    END_SESSION = "end_session"


class SyncOperation(BaseModel):
    operation_id: str = Field(..., description="Client-generated unique ID for idempotency")
    elder_id: str
    action: SyncActionType
    entity_id: str
    data: Dict[str, Any]
    client_timestamp: str
    status: str = Field(default="pending", description="'pending', 'synced', 'conflict'")


class SyncBatchRequest(BaseModel):
    elder_id: str
    operations: List[SyncOperation]
    last_synced_at: Optional[str] = None


class SyncBatchResponse(BaseModel):
    elder_id: str
    processed_count: int
    synced_operations: List[str]  # operation_ids successfully processed
    rejected_operations: List[Dict[str, str]] = []  # operation_id -> reason
    server_time: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


# ==============================================================================
# 8. CAREGIVER ACCOUNTS, PROFILES & DASHBOARD SCHEMAS
# ==============================================================================

class CaregiverRole(str, Enum):
    FAMILY = "family"
    NURSE = "nurse"
    OTHER = "other"


class CaregiverSignupRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=100)
    password: str = Field(..., min_length=6)
    phone: Optional[str] = None
    role: str = "family"


class CaregiverLoginRequest(BaseModel):
    email: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class CaregiverProfile(BaseModel):
    caregiver_id: str
    name: str
    email: str
    phone: Optional[str] = None
    role: str = "family"
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    is_active: bool = True


class CaregiverInDB(CaregiverProfile):
    hashed_password: str


class CaregiverAuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    caregiver: CaregiverProfile
    expires_in_days: int = 30


class LinkElderRequest(BaseModel):
    caregiver_linking_code: str = Field(..., min_length=3, max_length=50)


class CaregiverMedicationCreate(BaseModel):
    name: str = Field(..., min_length=1)
    dosage: str = Field(..., min_length=1)
    times: Optional[List[str]] = None
    diet: Optional[str] = None
    schedules: Optional[List[MedicationDosageSchedule]] = None
    instructions: Optional[str] = None
    prescribed_by: Optional[str] = None


class CaregiverMedicationUpdate(BaseModel):
    name: Optional[str] = None
    dosage: Optional[str] = None
    times: Optional[List[str]] = None
    diet: Optional[str] = None
    schedules: Optional[List[MedicationDosageSchedule]] = None
    instructions: Optional[str] = None
    prescribed_by: Optional[str] = None
    is_active: Optional[bool] = None


class CaregiverMedicationLogCreate(BaseModel):
    medicine_id: str
    medicine_name: str
    scheduled_time: str
    taken_status: str = Field(default="taken", description="'taken', 'missed', 'snoozed', 'skipped'")
    notes: Optional[str] = None


class CaregiverReminderCreate(BaseModel):
    title: str = Field(..., min_length=1)
    time: str = Field(..., min_length=1, description="HH:MM format, e.g. 08:00")
    type: str = Field(default="Supplement", description="'Supplement', 'Wellness', 'Routine'")
    dose: str = Field(default="", description="e.g. 500mg • After Breakfast")


class CaregiverHealthDiaryCreate(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    mood_rating: Optional[int] = Field(default=None, ge=1, le=5)
    sleep_quality: Optional[str] = Field(default=None)
    pain_level: Optional[int] = Field(default=None, ge=0, le=10)
    bp_systolic: Optional[int] = Field(default=None, ge=50, le=260)
    bp_diastolic: Optional[int] = Field(default=None, ge=30, le=160)
    blood_sugar: Optional[float] = Field(default=None, ge=20, le=600)
    blood_sugar_context: Optional[str] = None
    water_intake_glasses: Optional[float] = Field(default=None, gt=0, le=40)
    water_intake_ml: Optional[int] = Field(default=None, gt=0, le=10000)
    sleep_hours: Optional[float] = Field(default=None, gt=0, le=24)
    activity_steps: Optional[int] = Field(default=None, ge=0, le=100000)
    activity_summary: Optional[str] = None
    meal_info: Optional[str] = None
    notes: Optional[str] = None


class CaregiverCopilotChatRequest(BaseModel):
    elder_id: str
    message: str
    history: Optional[List[Dict[str, str]]] = None


# ==============================================================================
# 6. EMERGENCY SOS ALERTS
# ==============================================================================

class EmergencyAlertStatus(str, Enum):
    ACTIVE = "active"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"
    CANCELLED = "cancelled"


class EmergencyLocation(BaseModel):
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    address: Optional[str] = None
    accuracy: Optional[float] = None


class EmergencyAlertCreate(BaseModel):
    elder_id: Optional[str] = None
    location: Optional[EmergencyLocation] = None
    notes: Optional[str] = None
    client_timestamp: Optional[str] = None


class EmergencyAlert(BaseModel):
    id: str
    elder_id: str
    elder_name: str
    status: EmergencyAlertStatus = EmergencyAlertStatus.ACTIVE
    timestamp: str
    location: Optional[EmergencyLocation] = None
    emergency_contact: Optional[str] = None
    caregiver_name: Optional[str] = None
    caregiver_phone: Optional[str] = None
    notes: Optional[str] = None
    acknowledged_by: Optional[str] = None
    acknowledged_at: Optional[str] = None
    resolved_by: Optional[str] = None
    resolved_at: Optional[str] = None


class EmergencyAlertAcknowledgeRequest(BaseModel):
    notes: Optional[str] = None


class EmergencyAlertResolveRequest(BaseModel):
    resolution_notes: Optional[str] = None


class SosDeviceRegisterRequest(BaseModel):
    elder_id: Optional[str] = Field(default=None, description="Target elder ID (required when registered by a caregiver)")
    device_name: str = Field(default="ESP32 SOS Button", min_length=1, max_length=100)


class SosDeviceInfo(BaseModel):
    device_id: str
    elder_id: str
    device_name: str
    token_prefix: str
    is_active: bool = True
    created_by: str
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_used_at: Optional[str] = None
    revoked_at: Optional[str] = None


class SosDeviceInDB(SosDeviceInfo):
    token_hash: str


class SosDeviceRegisterResponse(BaseModel):
    ok: bool = True
    message: str
    device: SosDeviceInfo
    device_token: str = Field(..., description="One-time plaintext device token; store in ESP32 WiFiManager config")


