"""
Emergency SOS API Router.
Handles:
- Immediate elder SOS alert dispatch with timestamp and optional location
- Cooldown and duplicate alert prevention (debouncing rapid accidental clicks)
- Caregiver notification, live polling feed, acknowledgment, and resolution lifecycle
- Gender-neutral Malayalam voice confirmation via Edge-TTS
- Strict caregiver authorization verification
"""

import asyncio
import hashlib
import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.database.mongodb import get_central_db
from backend.database.schemas import (
    EmergencyAlert,
    EmergencyAlertCreate,
    EmergencyAlertStatus,
    EmergencyAlertAcknowledgeRequest,
    EmergencyAlertResolveRequest,
    EmergencyLocation,
    SosDeviceInDB,
    SosDeviceRegisterRequest,
    SosDeviceRegisterResponse,
)
try:
    from auth.security import (
        get_current_caregiver_id,
        decode_access_token,
    )
except (ImportError, ModuleNotFoundError):
    from backend.auth.security import (
        get_current_caregiver_id,
        decode_access_token,
    )

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Emergency SOS"])
bearer_scheme = HTTPBearer(auto_error=False)

# Gender-neutral, reassuring Malayalam confirmation message
SOS_SPOKEN_MALAYALAM = "സഹായത്തിനായുള്ള സന്ദേശം കെയർഗിവർക്ക് അയച്ചിട്ടുണ്ട്. പേടിക്കേണ്ടതില്ല, ഉടൻ തന്നെ സഹായമെത്തും."


def _hash_device_token(raw_token: str) -> str:
    """Computes SHA-256 hex digest of a raw SOS device token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _credentials_to_auth_header(
    credentials: Optional[HTTPAuthorizationCredentials],
) -> Optional[str]:
    """Converts FastAPI HTTPBearer credentials to 'Bearer <token>' header format."""
    if not credentials or not credentials.credentials:
        return None
    return f"Bearer {credentials.credentials}"


def _extract_bearer_token(authorization: Optional[str]) -> str:
    """Extracts a Bearer token from the Authorization header or raises 401."""
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header.",
        )
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Expected 'Bearer <token>'.",
        )
    return parts[1].strip()


def _resolve_elder_id(
    payload: EmergencyAlertCreate,
    authorization: Optional[str] = None,
    db: Any = None,
) -> str:
    """
    Strictly authenticates the caller via either:
    1. A registered hardware SOS device token (Authorization: Bearer ec_dev_...)
    2. A valid Elder JWT token (Authorization: Bearer <jwt>)
    Prevents unauthenticated elder_id spoofing.
    """
    token = _extract_bearer_token(authorization)
    requested_elder_id = payload.elder_id.strip() if payload.elder_id else ""

    if token.startswith("ec_dev_"):
        if db is None:
            db = get_central_db()
        device = db.get_sos_device_by_token_hash(_hash_device_token(token))
        if not device or not device.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or revoked SOS device token.",
            )
        if requested_elder_id and requested_elder_id != "default_elder" and requested_elder_id != device.elder_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Device token is not authorized for the specified elder.",
            )
        db.touch_sos_device_last_used(device.device_id)
        return device.elder_id

    token_payload = decode_access_token(token)
    if token_payload.get("user_type") == "caregiver":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Caregiver tokens cannot directly trigger elder SOS alerts.",
        )
    sub = token_payload.get("sub")
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token payload missing elder identifier.",
        )
    auth_elder_id = str(sub)
    if requested_elder_id and requested_elder_id != "default_elder" and requested_elder_id != auth_elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Authenticated elder does not match payload elder_id.",
        )
    return auth_elder_id


def _resolve_device_manager_elder(
    authorization: Optional[str],
    target_elder_id: Optional[str],
    db: Any,
) -> tuple[str, str]:
    """
    Authenticates an elder or authorized caregiver for SOS device management.
    Returns (elder_id, actor_label).
    """
    token = _extract_bearer_token(authorization)
    token_payload = decode_access_token(token)
    sub = token_payload.get("sub")
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
        )

    if token_payload.get("user_type") == "caregiver":
        caregiver_id = str(sub)
        if not target_elder_id or not target_elder_id.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="elder_id is required when a caregiver registers or views an elder's SOS device.",
            )
        elder_id = target_elder_id.strip()
        if not db.is_caregiver_authorized_for_elder(caregiver_id, elder_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You are not authorized to manage SOS devices for this elder.",
            )
        return elder_id, f"caregiver:{caregiver_id}"

    elder_id = str(sub)
    if target_elder_id and target_elder_id.strip() and target_elder_id.strip() != elder_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Cannot manage SOS devices for another elder.",
        )
    return elder_id, f"elder:{elder_id}"


async def _synthesize_sos_audio_bg(audio_id: str, text: str):
    try:
        from main import audio_data_cache, _generate_tts_audio
        if audio_id not in audio_data_cache:
            audio_bytes = await _generate_tts_audio(text)
            audio_data_cache[audio_id] = audio_bytes
    except Exception as err:
        logger.warning("Background TTS synthesis error for SOS: %s", err)


@router.post(
    "/api/emergency/sos",
    summary="Trigger an Emergency SOS alert",
    status_code=status.HTTP_201_CREATED,
)
async def trigger_emergency_sos(
    payload: EmergencyAlertCreate,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
):
    """
    Creates an emergency alert with elder details, timestamp, and location if provided.
    Includes duplicate prevention: if an active alert was already raised in the last 60s,
    it returns the existing active alert without creating a spam duplicate.
    """
    db = get_central_db()
    authorization = _credentials_to_auth_header(credentials)
    elder_id = _resolve_elder_id(payload, authorization, db=db)

    elder = db.get_elder_by_id(elder_id)
    if not elder:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Elder with identifier '{elder_id}' does not exist.",
        )

    # 1. Duplicate / Debounce Prevention within 60-second cooldown window
    existing_alert = db.get_active_emergency_alert_for_elder(elder_id, cooldown_seconds=60)
    if existing_alert:
        # Pre-synthesize or fetch existing TTS audio
        audio_id = hashlib.sha256(SOS_SPOKEN_MALAYALAM.encode("utf-8")).hexdigest()[:16]
        audio_url = f"/api/tts/stream/{audio_id}"
        try:
            from main import tts_text_cache
            tts_text_cache[audio_id] = SOS_SPOKEN_MALAYALAM
            asyncio.create_task(_synthesize_sos_audio_bg(audio_id, SOS_SPOKEN_MALAYALAM))
        except Exception:
            pass
        return {
            "ok": True,
            "is_duplicate": True,
            "message": "സഹായ സന്ദേശം നിലവിൽ അയച്ചിട്ടുണ്ട്. കെയർഗിവർ ഉടൻ പ്രതികരിക്കും.",
            "alert": existing_alert.model_dump(),
            "spoken_text": SOS_SPOKEN_MALAYALAM,
            "spoken_message": SOS_SPOKEN_MALAYALAM,
            "audio_url": audio_url,
        }

    # 2. Build New Emergency Alert Record
    now_iso = payload.client_timestamp or datetime.now(timezone.utc).isoformat()
    alert_id = f"sos_{elder_id}_{int(time.time() * 1000)}_{secrets.token_hex(2)}"

    alert = EmergencyAlert(
        id=alert_id,
        elder_id=elder.elder_id,
        elder_name=elder.name,
        status=EmergencyAlertStatus.ACTIVE,
        timestamp=now_iso,
        location=payload.location,
        emergency_contact=elder.emergency_contact or elder.phone_number,
        caregiver_name=elder.caregiver_name,
        caregiver_phone=elder.caregiver_phone,
        notes=payload.notes or "അടിയന്തര സഹായം അഭ്യർത്ഥിച്ചു (Immediate assistance requested)",
    )

    # 3. Dual-persist (SQLite + MongoDB)
    db.save_emergency_alert(alert)

    # 4. Generate & Cache Gender-Neutral Malayalam TTS Voice Response
    audio_id = hashlib.sha256(SOS_SPOKEN_MALAYALAM.encode("utf-8")).hexdigest()[:16]
    audio_url = f"/api/tts/stream/{audio_id}"

    try:
        from main import tts_text_cache
        tts_text_cache[audio_id] = SOS_SPOKEN_MALAYALAM
        # Non-blocking background task: ensures SOS dispatch responds in < 15ms
        asyncio.create_task(_synthesize_sos_audio_bg(audio_id, SOS_SPOKEN_MALAYALAM))
    except Exception as tts_err:
        logger.warning("Could not register SOS Malayalam audio cache: %s", tts_err)

    return {
        "ok": True,
        "is_duplicate": False,
        "message": "അടിയന്തര സന്ദേശം കെയർഗിവർക്ക് വിജയകരമായി അയച്ചു.",
        "alert": alert.model_dump(),
        "spoken_text": SOS_SPOKEN_MALAYALAM,
        "spoken_message": SOS_SPOKEN_MALAYALAM,
        "audio_url": audio_url,
    }


@router.get(
    "/api/emergency/alerts/elder/{elder_id}",
    summary="Get recent emergency alerts for an elder",
)
def get_elder_emergency_alerts(
    elder_id: str,
    limit: int = Query(default=20, ge=1, le=100),
):
    """Retrieves list of emergency alerts for a specific elder."""
    db = get_central_db()
    alerts = db.list_emergency_alerts_for_elder(elder_id, limit=limit)
    return {
        "ok": True,
        "alerts": [a.model_dump() for a in alerts],
        "count": len(alerts),
    }


@router.post(
    "/api/emergency/alerts/{alert_id}/cancel",
    summary="Cancel an active emergency alert (elder triggered)",
)
def cancel_emergency_alert(
    alert_id: str,
    notes: Optional[str] = Query(default="തെറ്റായി അമർത്തിയത് (Accidental trigger)"),
):
    """Allows an elder to mark an accidental alert cancelled."""
    db = get_central_db()
    alert = db.get_emergency_alert(alert_id)
    if not alert:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Emergency alert '{alert_id}' not found.",
        )
    if alert.status == EmergencyAlertStatus.RESOLVED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot cancel an already resolved alert.",
        )

    updated = db.update_emergency_alert_status(alert_id, "cancelled", user_name="Elder", notes=notes)
    return {
        "ok": True,
        "message": "അടിയന്തര സന്ദേശം റദ്ദാക്കി.",
        "alert": updated.model_dump() if updated else None,
    }


# ==============================================================================
# CAREGIVER EMERGENCY DASHBOARD ENDPOINTS
# ==============================================================================

@router.get(
    "/api/caregiver/emergency-alerts",
    summary="List emergency alerts for all authorized linked elders",
)
def get_caregiver_emergency_alerts(
    caregiver_id: str = Depends(get_current_caregiver_id),
    status: Optional[str] = Query(default=None, description="'active', 'acknowledged', 'resolved'"),
    limit: int = Query(default=50, ge=1, le=200),
):
    """
    Returns emergency alerts strictly scoped to elders linked to the requesting caregiver.
    Filters by status if provided (e.g. status=active).
    """
    db = get_central_db()
    alerts = db.list_emergency_alerts_for_caregiver(caregiver_id, status=status, limit=limit)
    return {
        "ok": True,
        "alerts": [a.model_dump() for a in alerts],
        "count": len(alerts),
    }


@router.post(
    "/api/caregiver/emergency-alerts/{alert_id}/acknowledge",
    summary="Acknowledge an emergency alert",
)
def acknowledge_emergency_alert(
    alert_id: str,
    payload: EmergencyAlertAcknowledgeRequest = EmergencyAlertAcknowledgeRequest(),
    caregiver_id: str = Depends(get_current_caregiver_id),
):
    """
    Marks an emergency alert as acknowledged by the caregiver.
    Verifies that the requesting caregiver is linked to the elder.
    """
    db = get_central_db()
    alert = db.get_emergency_alert(alert_id)
    if not alert:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Emergency alert '{alert_id}' not found.",
        )

    # Strictly enforce authorization on the associated elder
    if not db.is_caregiver_authorized_for_elder(caregiver_id, alert.elder_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to view or manage this elder's alerts.",
        )

    caregiver = db.get_caregiver_by_id(caregiver_id)
    caregiver_name = caregiver.name if caregiver else "Caregiver"

    updated = db.update_emergency_alert_status(
        alert_id=alert_id,
        status="acknowledged",
        user_name=caregiver_name,
        notes=payload.notes,
    )
    return {
        "ok": True,
        "message": f"Alert acknowledged by {caregiver_name}.",
        "alert": updated.model_dump() if updated else None,
    }


@router.post(
    "/api/caregiver/emergency-alerts/{alert_id}/resolve",
    summary="Resolve an emergency alert",
)
def resolve_emergency_alert(
    alert_id: str,
    payload: EmergencyAlertResolveRequest = EmergencyAlertResolveRequest(),
    caregiver_id: str = Depends(get_current_caregiver_id),
):
    """
    Marks an emergency alert as resolved by the caregiver with incident resolution notes.
    Verifies caregiver authorization.
    """
    db = get_central_db()
    alert = db.get_emergency_alert(alert_id)
    if not alert:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Emergency alert '{alert_id}' not found.",
        )

    # Strictly enforce authorization
    if not db.is_caregiver_authorized_for_elder(caregiver_id, alert.elder_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to resolve this elder's alerts.",
        )

    caregiver = db.get_caregiver_by_id(caregiver_id)
    caregiver_name = caregiver.name if caregiver else "Caregiver"

    updated = db.update_emergency_alert_status(
        alert_id=alert_id,
        status="resolved",
        user_name=caregiver_name,
        notes=payload.resolution_notes,
    )
    return {
        "ok": True,
        "message": f"Alert marked resolved by {caregiver_name}.",
        "alert": updated.model_dump() if updated else None,
    }


# ==============================================================================
# HARDWARE SOS DEVICE REGISTRATION & AUTHENTICATION (ESP32)
# ==============================================================================

@router.post(
    "/api/emergency/devices/register",
    response_model=SosDeviceRegisterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a physical ESP32 SOS button for an elder",
)
def register_sos_device(
    payload: SosDeviceRegisterRequest,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
):
    """
    Registers a dedicated hardware SOS button for an elder and returns a one-time
    revocable device token (`ec_dev_...`) to configure in the ESP32 WiFiManager portal.
    Only the elder themselves or an authorized linked caregiver may register a device.
    """
    db = get_central_db()
    authorization = _credentials_to_auth_header(credentials)
    elder_id, actor = _resolve_device_manager_elder(authorization, payload.elder_id, db)

    elder = db.get_elder_by_id(elder_id)
    if not elder:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Elder with identifier '{elder_id}' does not exist.",
        )

    device_id = f"dev_{secrets.token_hex(6)}"
    raw_token = f"ec_dev_{secrets.token_urlsafe(32)}"
    token_hash = _hash_device_token(raw_token)

    device = SosDeviceInDB(
        device_id=device_id,
        elder_id=elder.elder_id,
        device_name=payload.device_name.strip(),
        token_hash=token_hash,
        token_prefix=raw_token[:14],
        is_active=True,
        created_by=actor,
    )
    info = db.save_sos_device(device)
    return SosDeviceRegisterResponse(
        ok=True,
        message="Physical SOS device registered. Save the device_token in ESP32 WiFiManager now; it will not be shown again.",
        device=info,
        device_token=raw_token,
    )


@router.get(
    "/api/emergency/devices",
    summary="List registered physical SOS devices for an elder",
)
def list_sos_devices(
    elder_id: Optional[str] = Query(default=None),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
):
    """Lists registered SOS devices (without exposing token secrets)."""
    db = get_central_db()
    authorization = _credentials_to_auth_header(credentials)
    resolved_elder_id, _ = _resolve_device_manager_elder(authorization, elder_id, db)
    devices = db.list_sos_devices_for_elder(resolved_elder_id)
    return {
        "ok": True,
        "elder_id": resolved_elder_id,
        "devices": [d.model_dump() for d in devices],
        "count": len(devices),
    }


@router.delete(
    "/api/emergency/devices/{device_id}",
    summary="Revoke a registered physical SOS device",
)
def revoke_sos_device(
    device_id: str,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
):
    """Revokes an ESP32 SOS device token so it can no longer trigger alerts."""
    db = get_central_db()
    existing = db.get_sos_device_by_id(device_id)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SOS device '{device_id}' not found.",
        )
    authorization = _credentials_to_auth_header(credentials)
    _resolve_device_manager_elder(authorization, existing.elder_id, db)
    revoked = db.revoke_sos_device(device_id)
    return {
        "ok": True,
        "message": f"SOS device '{device_id}' revoked.",
        "device": revoked.model_dump() if revoked else None,
    }
