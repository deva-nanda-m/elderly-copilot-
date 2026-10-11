"""
FastAPI Authentication & Elder Profile Router.
Exposes endpoints for:
- POST /api/auth/signup (Elder account creation)
- POST /api/auth/login (Elder authentication)
- GET  /api/auth/me (Session restoration & profile check)
- POST /api/auth/logout (Session termination)
- GET  /api/elders/{elder_id}/profile (Profile retrieval)
- POST /api/sync (Offline queue synchronization)
"""

from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Depends, status
from typing import Optional, List

from database.schemas import (
    ElderSignupRequest,
    ElderLoginRequest,
    AuthTokenResponse,
    ElderProfile,
    ElderInDB,
    SyncBatchRequest,
    SyncBatchResponse,
    ChatMessageRecord,
    Medicine,
    MedicationLog,
)
from database.mongodb import get_central_db
from .security import (
    hash_password,
    verify_password,
    generate_caregiver_linking_code,
    generate_elder_id,
    create_access_token,
    get_current_elder_id,
)

router = APIRouter(prefix="/api", tags=["Authentication & Elder Profiles"])


@router.post(
    "/auth/signup",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new Elder account",
    description="Registers an elderly user, hashes password, assigns an immutable elder_id and a caregiver linking code.",
)
async def signup(payload: ElderSignupRequest):
    db = get_central_db()

    # Check if login identifier is already registered
    existing = db.get_elder_by_identifier(payload.login_identifier)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"An account with identifier '{payload.login_identifier}' already exists. Please log in instead.",
        )

    # Generate unique IDs
    elder_id = generate_elder_id()
    linking_code = generate_caregiver_linking_code()

    # Hash password securely
    hashed_pw = hash_password(payload.password)

    elder_in_db = ElderInDB(
        elder_id=elder_id,
        login_identifier=payload.login_identifier.strip().lower(),
        hashed_password=hashed_pw,
        name=payload.name.strip(),
        preferred_language=payload.preferred_language,
        emergency_contact=payload.emergency_contact,
        caregiver_name=payload.caregiver_name,
        caregiver_linking_code=linking_code,
    )

    saved_profile = db.save_elder(elder_in_db)
    token = create_access_token(
        elder_id=saved_profile.elder_id,
        login_identifier=saved_profile.login_identifier,
        name=saved_profile.name,
    )

    return AuthTokenResponse(
        access_token=token,
        token_type="bearer",
        elder=saved_profile,
    )


@router.post(
    "/auth/login",
    response_model=AuthTokenResponse,
    summary="Log in to existing Elder account",
    description="Verifies elder credentials and returns an authenticated JWT token.",
)
async def login(payload: ElderLoginRequest):
    db = get_central_db()
    elder = db.get_elder_by_identifier(payload.login_identifier)

    if not elder:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username/phone number or password.",
        )

    if not verify_password(payload.password, elder.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username/phone number or password.",
        )

    if not elder.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is deactivated. Please consult your caregiver.",
        )

    token = create_access_token(
        elder_id=elder.elder_id,
        login_identifier=elder.login_identifier,
        name=elder.name,
    )

    profile = ElderProfile(
        elder_id=elder.elder_id,
        login_identifier=elder.login_identifier,
        name=elder.name,
        preferred_language=elder.preferred_language,
        emergency_contact=elder.emergency_contact,
        caregiver_name=elder.caregiver_name,
        caregiver_linking_code=elder.caregiver_linking_code,
        created_at=elder.created_at,
        updated_at=elder.updated_at,
        is_active=elder.is_active,
    )

    return AuthTokenResponse(
        access_token=token,
        token_type="bearer",
        elder=profile,
    )


@router.get(
    "/auth/me",
    response_model=ElderProfile,
    summary="Restore active session and profile",
    description="Restores an active session from the JWT token so the elder does not need to log in repeatedly.",
)
async def get_me(current_elder_id: str = Depends(get_current_elder_id)):
    db = get_central_db()
    profile = db.get_elder_by_id(current_elder_id)
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Elder profile not found.",
        )
    return profile


@router.post(
    "/auth/logout",
    summary="Log out of session",
    description="Logs out the current session.",
)
async def logout(current_elder_id: str = Depends(get_current_elder_id)):
    return {
        "status": "success",
        "message": "Logged out successfully.",
        "elder_id": current_elder_id,
    }


@router.get(
    "/elders/{elder_id}/profile",
    response_model=ElderProfile,
    summary="Get elder profile by ID",
    description="Fetches an elder profile with authorization check ensuring caller has access.",
)
async def get_elder_profile(
    elder_id: str,
    current_elder_id: str = Depends(get_current_elder_id),
):
    # Enforce data isolation: elder can only view their own profile
    if current_elder_id != elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: cannot access another elder's profile.",
        )

    db = get_central_db()
    profile = db.get_elder_by_id(elder_id)
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Elder profile not found.",
        )
    return profile


@router.post(
    "/sync",
    response_model=SyncBatchResponse,
    summary="Sync offline operations queue",
    description="Idempotent, duplicate-safe synchronization endpoint for offline chat messages, medication logs, and health diary.",
)
async def sync_offline_operations(
    payload: SyncBatchRequest,
    current_elder_id: str = Depends(get_current_elder_id),
):
    if current_elder_id != payload.elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot sync records for a different elder account.",
        )

    db = get_central_db()
    response = db.process_sync_batch(payload.elder_id, payload.operations)
    return response


@router.get(
    "/elders/{elder_id}/chat-history",
    response_model=List[ChatMessageRecord],
    summary="Get elder chat history",
    description="Retrieves chat history for an elder with strict authorization check.",
)
async def get_elder_chat_history(
    elder_id: str,
    limit: int = 50,
    current_elder_id: str = Depends(get_current_elder_id),
):
    if current_elder_id != elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: cannot view another elder's chat history.",
        )

    db = get_central_db()
    return db.get_chat_history(elder_id=elder_id, limit=limit)


@router.get(
    "/elders/{elder_id}/medications",
    summary="Get active medication schedule for authorized elder",
    description="Fetches prescribed medication schedules for the elder.",
)
async def get_elder_medications(
    elder_id: str,
    current_elder_id: str = Depends(get_current_elder_id),
):
    if current_elder_id != elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: cannot view another elder's medication schedule.",
        )
    db = get_central_db()
    meds = db.get_medicines(elder_id)
    return {"elder_id": elder_id, "medications": [m.model_dump() for m in meds]}


@router.post(
    "/elders/{elder_id}/medications",
    summary="Register medication schedule for authorized elder",
    description="Saves a prescribed medication schedule from an authorized source.",
)
async def add_elder_medication(
    elder_id: str,
    payload: dict,
    current_elder_id: str = Depends(get_current_elder_id),
):
    if current_elder_id != elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: cannot modify another elder's medication schedule.",
        )
    db = get_central_db()
    med_id = payload.get("id") or f"med_{elder_id}_{int(datetime.now(timezone.utc).timestamp()*1000)}"
    med = Medicine(
        id=med_id,
        elder_id=elder_id,
        name=payload["name"],
        dosage=payload["dosage"],
        schedules=payload.get("schedules", []),
        instructions=payload.get("instructions"),
        is_active=payload.get("is_active", True),
        prescribed_by=payload.get("prescribed_by", "Authorized Care Provider"),
    )
    db.save_medicine(med)
    return {"ok": True, "message": "Medication schedule saved.", "medication": med.model_dump()}


@router.put(
    "/elders/{elder_id}/medications/{med_id}",
    summary="Update medication schedule for authorized elder",
)
async def update_elder_medication(
    elder_id: str,
    med_id: str,
    payload: dict,
    current_elder_id: str = Depends(get_current_elder_id),
):
    if current_elder_id != elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: cannot modify another elder's medication schedule.",
        )
    db = get_central_db()
    existing = db.get_medicine(med_id, elder_id)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Medication with id '{med_id}' not found.",
        )
    now_iso = datetime.now(timezone.utc).isoformat()
    updated = Medicine(
        id=med_id,
        elder_id=elder_id,
        name=payload.get("name", existing.name),
        dosage=payload.get("dosage", existing.dosage),
        schedules=payload.get("schedules") or existing.schedules,
        instructions=payload.get("instructions", existing.instructions),
        is_active=payload.get("is_active", existing.is_active),
        prescribed_by=payload.get("prescribed_by", existing.prescribed_by),
        created_at=existing.created_at,
        updated_at=now_iso,
    )
    db.save_medicine(updated)
    return {"ok": True, "message": "Medication updated.", "medication": updated.model_dump()}


@router.delete(
    "/elders/{elder_id}/medications/{med_id}",
    summary="Delete medication schedule for authorized elder",
)
async def delete_elder_medication(
    elder_id: str,
    med_id: str,
    current_elder_id: str = Depends(get_current_elder_id),
):
    if current_elder_id != elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: cannot delete another elder's medication schedule.",
        )
    db = get_central_db()
    deleted = db.delete_medicine(med_id, elder_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Medication with id '{med_id}' not found.",
        )
    return {"ok": True, "message": "Medication deleted.", "medication_id": med_id}


@router.get(
    "/elders/{elder_id}/medication-logs",
    summary="Get medication adherence logs for authorized elder",
    description="Retrieves recorded responses (taken, snoozed, skipped) for the elder.",
)
async def get_elder_medication_logs(
    elder_id: str,
    limit: int = 50,
    current_elder_id: str = Depends(get_current_elder_id),
):
    if current_elder_id != elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: cannot access another elder's medication logs.",
        )
    db = get_central_db()
    logs = db.get_medication_logs(elder_id, limit=limit)
    return {"elder_id": elder_id, "logs": [l.model_dump() for l in logs]}


@router.post(
    "/elders/{elder_id}/medication-logs",
    summary="Record medication adherence response for authorized elder",
    description="Saves elder response (taken, remind later/snoozed, not taken/skipped) for a scheduled dose.",
)
async def log_elder_medication_response(
    elder_id: str,
    payload: dict,
    current_elder_id: str = Depends(get_current_elder_id),
):
    if current_elder_id != elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: cannot record medication log for another elder.",
        )
    db = get_central_db()
    now_iso = datetime.now(timezone.utc).isoformat()
    log_id = payload.get("id") or f"log_{elder_id}_{int(datetime.now(timezone.utc).timestamp()*1000)}"
    record = MedicationLog(
        id=log_id,
        elder_id=elder_id,
        medicine_id=payload.get("medicine_id", "unknown"),
        medicine_name=payload.get("medicine_name", "Medicine"),
        scheduled_time=payload.get("scheduled_time", now_iso),
        taken_status=payload.get("taken_status", "taken"),
        taken_at=payload.get("taken_at", now_iso),
        notes=payload.get("notes"),
        timestamp=payload.get("timestamp", now_iso),
    )
    db.save_medication_log(record)
    return {"ok": True, "message": "Medication adherence response recorded.", "log": record.model_dump()}

