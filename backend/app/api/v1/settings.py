"""
System settings API endpoints for FaceGate AI.

Provides persistent key-value configuration for recognition thresholds,
camera properties, AI models, and access control policies directly in PostgreSQL.
"""
from typing import Any, Dict
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.security import get_current_active_admin, get_current_user, require_permission
from app.database.session import get_db
from app.models.audit import AuditLog
from app.models.setting import SystemSetting
from app.models.user import User
from app.schemas.common import SystemSettingsOut, SystemSettingsUpdate

# ---------------------------------------------------------------------------
# Default Settings Registry
# ---------------------------------------------------------------------------
DEFAULT_RECOGNITION_THRESHOLD = 0.60
DEFAULT_SIMILARITY_THRESHOLD = 0.82
DEFAULT_AI_MODEL = "MobileNet v3 (Fast)"
DEFAULT_DOOR_UNLOCK_DURATION = 10

SYSTEM_DEFAULT_SETTINGS: Dict[str, Any] = {
    "min_face_size": 60,
    "max_face_size": 300,
    "recognition.min_face_size": "60",
    "recognition.max_face_size": "300",
    "confidence_score": 0.90,
    "recognition.confidence_required": "0.90",
    "resolution": "1280 × 720 (720p)",
    "camera.resolution": "1280 × 720 (720p)",
    "target_fps": 15,
    "camera.fps": "15",
    "tensor_rt": True,
    "system.tensorrt": "true",
    "auto_lock": True,
    "system.auto_lock_on_threat": "true",
    "alert_sound": True,
    "system.alert_sound": "true",
    "multi_face_mode": "reject_multi",
    "save_failed_photos": True,
    "alert_unknown_faces": True,
    "alert_low_confidence": True,
    "alert_camera_offline": True,
    "alert_held_door": True,
}

router = APIRouter()


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------
def _extract_scalar(value: Any) -> Any:
    """Extract primitive value from a JSONB wrapped dictionary or return scalar.

    Args:
        value (Any): Raw value retrieved from the database.

    Returns:
        Any: Unwrapped scalar value.
    """
    if isinstance(value, dict):
        for candidate_key in ("value", "threshold", "seconds", "mode", "enabled"):
            if candidate_key in value:
                return value[candidate_key]
        if len(value) == 1:
            return list(value.values())[0]
    return value


def _get_settings_dict(db: Session) -> Dict[str, Any]:
    """Retrieve all system settings from database and harmonize aliases with defaults.

    Args:
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Comprehensive dictionary of configured settings.
    """
    rows = db.query(SystemSetting).all()
    raw_dict: Dict[str, Any] = {r.key: _extract_scalar(r.value) for r in rows}

    # Step 1: Resolve recognition threshold
    rec_thresh_raw = (
        raw_dict.get("recognition.threshold")
        or raw_dict.get("recognition_threshold")
        or raw_dict.get("detection_threshold")
        or DEFAULT_RECOGNITION_THRESHOLD
    )
    try:
        rec_thresh_val = float(rec_thresh_raw)
    except (ValueError, TypeError):
        rec_thresh_val = DEFAULT_RECOGNITION_THRESHOLD

    # Step 2: Resolve similarity threshold
    sim_thresh_raw = (
        raw_dict.get("recognition.similarity_threshold")
        or raw_dict.get("similarity_threshold")
        or DEFAULT_SIMILARITY_THRESHOLD
    )
    try:
        sim_thresh_val = float(sim_thresh_raw)
    except (ValueError, TypeError):
        sim_thresh_val = DEFAULT_SIMILARITY_THRESHOLD

    # Step 3: Resolve AI model and door delay
    ai_model = (
        raw_dict.get("recognition.model")
        or raw_dict.get("ai_model")
        or DEFAULT_AI_MODEL
    )
    door_duration = (
        raw_dict.get("door_unlock_duration")
        or raw_dict.get("auto_lock_delay")
        or DEFAULT_DOOR_UNLOCK_DURATION
    )

    settings_dict = dict(raw_dict)

    # Step 4: Harmonize aliases across UI modules
    settings_dict["recognition.threshold"] = str(rec_thresh_val)
    settings_dict["recognition_threshold"] = rec_thresh_val
    settings_dict["detection_threshold"] = rec_thresh_val

    settings_dict["recognition.similarity_threshold"] = str(sim_thresh_val)
    settings_dict["similarity_threshold"] = sim_thresh_val

    settings_dict["recognition.model"] = str(ai_model)
    settings_dict["ai_model"] = str(ai_model)

    settings_dict["door_unlock_duration"] = door_duration
    settings_dict["auto_lock_delay"] = door_duration

    # Step 5: Fill remaining defaults if missing
    for default_key, default_value in SYSTEM_DEFAULT_SETTINGS.items():
        if default_key not in settings_dict:
            settings_dict[default_key] = default_value

    return settings_dict


def _synchronize_setting_aliases(update_items: Dict[str, Any]) -> Dict[str, Any]:
    """Synchronize dotted and snake_case alias keys so they persist consistently.

    Args:
        update_items (Dict[str, Any]): Input settings to be updated.

    Returns:
        Dict[str, Any]: Synchronized dictionary containing all corresponding alias keys.
    """
    synced = dict(update_items)

    # Threshold aliases
    if "recognition.threshold" in synced:
        val = synced["recognition.threshold"]
        synced["recognition_threshold"] = val
        synced["detection_threshold"] = val
    elif "recognition_threshold" in synced:
        val = synced["recognition_threshold"]
        synced["recognition.threshold"] = str(val)
        synced["detection_threshold"] = val
    elif "detection_threshold" in synced:
        val = synced["detection_threshold"]
        synced["recognition.threshold"] = str(val)
        synced["recognition_threshold"] = val

    # Similarity threshold aliases
    if "recognition.similarity_threshold" in synced:
        val = synced["recognition.similarity_threshold"]
        synced["similarity_threshold"] = val
    elif "similarity_threshold" in synced:
        val = synced["similarity_threshold"]
        synced["recognition.similarity_threshold"] = str(val)

    # AI model aliases
    if "recognition.model" in synced:
        val = synced["recognition.model"]
        synced["ai_model"] = val
    elif "ai_model" in synced:
        val = synced["ai_model"]
        synced["recognition.model"] = str(val)

    return synced


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
@router.get("", response_model=SystemSettingsOut)
def get_settings(
    current_user: User = Depends(require_permission("settings:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve full system settings mapped from the database with default fallbacks.

    Args:
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        SystemSettingsOut: System settings response object.
    """
    return SystemSettingsOut(settings=_get_settings_dict(db))


@router.put("", response_model=SystemSettingsOut)
def update_settings(
    payload: SystemSettingsUpdate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Update system settings with bidirectional alias synchronization and audit logging.

    Args:
        payload (SystemSettingsUpdate): Key-value settings to update.
        current_user (User): Administrator user.
        db (Session): Database session.

    Returns:
        SystemSettingsOut: Updated system settings response.
    """
    # Step 1: Synchronize alias keys
    update_items = _synchronize_setting_aliases(dict(payload.settings))

    # Step 2: Persist each setting key
    for setting_key, setting_value in update_items.items():
        setting_record = db.query(SystemSetting).filter(SystemSetting.key == setting_key).first()
        value_payload = setting_value if isinstance(setting_value, dict) else {"value": setting_value}

        if not setting_record:
            setting_record = SystemSetting(
                key=setting_key,
                value=value_payload,
                category="general",
            )
            db.add(setting_record)
        else:
            setting_record.value = value_payload

    # Step 3: Write audit entry
    audit_entry = AuditLog(
        action="SETTINGS_UPDATE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="settings",
        details={"updated_keys": list(payload.settings.keys())},
    )
    db.add(audit_entry)
    db.commit()

    return SystemSettingsOut(settings=_get_settings_dict(db))
