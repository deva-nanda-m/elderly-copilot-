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

from fastapi import APIRouter, Depends, HTTPException, Header, Query, status

from backend.database.mongodb import get_central_db
from backend.database.schemas import (
    EmergencyAlert,
    EmergencyAlertCreate,
    EmergencyAlertStatus,
    EmergencyAlertAcknowledgeRequest,
    EmergencyAlertResolveRequest,
    EmergencyLocation,
)
from auth.security import (
    get_current_caregiver_id,
    decode_access_token,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Emergency SOS"])

# Gender-neutral, reassuring Malayalam confirmation message
SOS_SPOKEN_MALAYALAM = "സഹായത്തിനായുള്ള സന്ദേശം കെയർഗിവർക്ക് അയച്ചിട്ടുണ്ട്. പേടിക്കേണ്ടതില്ല, ഉടൻ തന്നെ സഹായമെത്തും."


def _resolve_elder_id(
    payload: EmergencyAlertCreate,
    authorization: Optional[str] = None,
) -> str:
    """Extracts verified elder_id from Authorization token or falls back to payload."""
    if authorization:
        try:
            parts = authorization.split()
            if len(parts) == 2 and parts[0].lower() == "bearer":
                token_payload = decode_access_token(parts[1])
                sub = token_payload.get("sub")
                if sub and (not payload.elder_id or payload.elder_id == "default_elder" or payload.elder_id == sub):
                    return str(sub)
        except Exception:
            pass

    if payload.elder_id and payload.elder_id.strip():
        return payload.elder_id.strip()

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Elder identifier is required to trigger an emergency alert.",
    )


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
    authorization: Optional[str] = Header(default=None),
):
    """
    Creates an emergency alert with elder details, timestamp, and location if provided.
    Includes duplicate prevention: if an active alert was already raised in the last 60s,
    it returns the existing active alert without creating a spam duplicate.
    """
    db = get_central_db()
    elder_id = _resolve_elder_id(payload, authorization)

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
