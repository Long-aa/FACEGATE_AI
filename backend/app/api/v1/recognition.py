"""
Face recognition and access verification API endpoints for FaceGate AI.
Provides real-time AI inference pipeline, biometric similarity matching,
access rule permission checks, virtual door actuation, and WebSocket telemetry broadcasting.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
import random
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import get_current_user, get_current_user_or_service, normalize_role
from app.core.utils import VIETNAM_TIMEZONE, compute_cosine_similarity, compute_face_similarity
from app.database.session import get_db
from app.integrations.ai_service_client import ai_client
from app.models.access_log import AccessLog
from app.models.access_rule import AccessRule
from app.models.alert import Alert
from app.models.camera import Camera
from app.models.door import Door
from app.models.face import FaceProfile
from app.models.setting import SystemSetting
from app.models.user import User
from app.services.alert_engine import (
    create_or_correlate_incident,
    get_policy_for_priority,
    serialize_alert,
)
from app.services.alert_throttler import alert_throttler
from app.services.notification_dispatcher import dispatch_external_channels
from app.websocket.manager import ws_manager

logger = logging.getLogger(__name__)

router = APIRouter()

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS & CONFIGURATION
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_RECOGNITION_THRESHOLD: float = 0.60
UNKNOWN_ALERT_INTERVAL_SECONDS: float = 5.0
NAMED_ALERT_INTERVAL_SECONDS: float = 3600.0
MIN_CONSECUTIVE_FRAMES_REQUIRED: int = 2
DEFAULT_AUTO_LOCK_SECONDS: int = 10


# ─────────────────────────────────────────────────────────────────────────────
# PYDANTIC SCHEMAS
# ─────────────────────────────────────────────────────────────────────────────

class VerifyRequest(BaseModel):
    """Request payload for real-time face verification."""
    camera_id: Optional[str] = Field(None, description="Identifier of the capturing camera")
    door_id: Optional[str] = Field(None, description="Identifier of the target door")
    employee_id: Optional[str] = Field(None, description="Manual employee ID override")
    face_vector: Optional[List[float]] = Field(None, description="Extracted 512D or 128D embedding vector")
    vector_algo: Optional[str] = Field(None, description="Algorithm tag: sface_128d | arcface_512d | geom_v2_128d | legacy_128d")
    image_base64: Optional[str] = Field(None, description="Raw image frame encoded in base64")
    simulated_confidence: Optional[float] = Field(None, description="Simulated confidence score for testing")
    liveness_score: Optional[float] = Field(None, description="Anti-spoofing score from camera stream")
    liveness_passed: Optional[bool] = Field(None, description="Explicit liveness boolean flag")
    threshold: Optional[float] = Field(None, description="Dynamic confidence threshold override")
    multi_frame_count: Optional[int] = Field(None, description="Consecutive confirmed frames counter")
    face_count: Optional[int] = Field(1, description="Number of detected faces in the frame")
    is_uploaded_photo: Optional[bool] = Field(False, description="True only for static uploaded photo verification")
    quality_score: Optional[float] = Field(None, description="Biometric frame quality score [0..1]")
    quality_issues: Optional[List[str]] = Field(None, description="Detected quality issues (TOO_DARK, TOO_BLURRY, ...)")


class VerifyResponse(BaseModel):
    """Structured response detailing access decision and telemetry."""
    result: str
    confidence: float
    user_name: str
    employee_id: Optional[str]
    department: Optional[str]
    door_id: Optional[str]
    door_name: str
    camera_id: Optional[str]
    camera_name: str
    door_unlocked: bool
    auto_lock_seconds: int
    liveness_passed: bool
    message: str
    log_id: str
    timestamp: str


# ─────────────────────────────────────────────────────────────────────────────
# BIOMETRIC SIMILARITY ALGORITHMS
# ─────────────────────────────────────────────────────────────────────────────

def compute_face_similarity_compat(vec_a: List[float], vec_b: List[float]) -> float:
    """Delegate similarity computation to shared utility helper."""
    return compute_face_similarity(vec_a, vec_b)


# ─────────────────────────────────────────────────────────────────────────────
# ACCESS PERMISSION RULE EVALUATOR
# ─────────────────────────────────────────────────────────────────────────────

def check_user_access_permission(db: Session, user: User, door: Door) -> Tuple[bool, str]:
    """Check if user is authorized through any matching active AccessRule."""
    now = datetime.now(timezone.utc)
    vn_time = now.astimezone(VIETNAM_TIMEZONE)
    current_time_str = vn_time.strftime("%H:%M:%S")
    current_day = vn_time.isoweekday()  # 1=Monday ... 7=Sunday

    rules = db.query(AccessRule).filter(
        AccessRule.door_id == door.id,
        AccessRule.is_active == True,
    ).all()

    if not rules:
        if door.door_type in ("entrance", "exit"):
            return True, "AUTHORIZED"
        return False, f"Chưa cấu hình phân quyền cho {door.name}"

    user_dept = (user.department or "").strip().lower()
    matched_rules: List[AccessRule] = []
    for rule in rules:
        if rule.user_id and rule.user_id == user.id:
            matched_rules.append(rule)
        elif rule.department and user_dept and rule.department.strip().lower() == user_dept:
            matched_rules.append(rule)
        elif rule.user_id is None and rule.department is None:
            matched_rules.append(rule)

    if not matched_rules:
        return False, f"Không có quyền ra vào tại {door.name} ({user.department or 'Nhân viên'})"

    last_denial_reason = f"Không có quyền ra vào tại {door.name}"
    for rule in matched_rules:
        if rule.allowed_days and current_day not in rule.allowed_days:
            day_label = f"thứ {current_day + 1}" if current_day < 7 else "Chủ Nhật"
            last_denial_reason = f"Không được phép truy cập vào ngày {day_label}"
            continue

        start_t = rule.start_time or "00:00:00"
        end_t = rule.end_time or "23:59:59"
        if not (start_t <= current_time_str <= end_t):
            last_denial_reason = f"Ngoài khung giờ được phép ({start_t} - {end_t})"
            continue

        return True, "AUTHORIZED"

    return False, last_denial_reason


# ─────────────────────────────────────────────────────────────────────────────
# PIPELINE HELPER FUNCTIONS (MODULAR ARCHITECTURE)
# ─────────────────────────────────────────────────────────────────────────────

def _resolve_target_devices(
    door_id: Optional[str],
    camera_id: Optional[str],
    db: Session,
) -> Tuple[Door, Optional[Camera]]:
    """Resolve active Door and optional Camera; reject explicit invalid IDs with 404."""
    door = None
    if door_id and door_id.strip():
        clean_door = door_id.strip()
        door = db.query(Door).filter(
            ((Door.id == clean_door) | (Door.door_code == clean_door) | (Door.name == clean_door)),
            Door.is_deleted == False,
        ).first()
        if not door:
            raise HTTPException(
                status_code=404,
                detail=f"Không tìm thấy thiết bị cửa '{clean_door}' hoặc đã bị xóa.",
            )
    else:
        door = (
            db.query(Door).filter(Door.name.ilike("%Cửa chính%"), Door.is_deleted == False).first()
            or db.query(Door).filter(Door.door_type == "entrance", Door.is_deleted == False).first()
            or db.query(Door).filter(Door.is_deleted == False).first()
        )

    if not door:
        raise HTTPException(status_code=500, detail="Không tìm thấy thiết bị cửa khả dụng trong hệ thống.")

    camera = None
    if camera_id and camera_id.strip():
        clean_cam = camera_id.strip()
        camera = db.query(Camera).filter(
            ((Camera.id == clean_cam) | (Camera.camera_code == clean_cam)),
            Camera.is_deleted == False,
        ).first()
        if not camera:
            raise HTTPException(
                status_code=404,
                detail=f"Không tìm thấy camera '{clean_cam}' hoặc đã bị xóa.",
            )
    else:
        camera = db.query(Camera).filter(Camera.is_deleted == False).first()

    return door, camera


async def _extract_ai_features_if_present(
    payload: VerifyRequest,
    allow_uploaded_photo_bypass: bool = False,
) -> Optional[str]:
    """Invoke external AI Microservice to extract SFace 128D / ArcFace 512D embeddings and check liveness."""
    if not payload.image_base64:
        return None

    try:
        model_ready, _ = await ai_client.is_model_ready()
        if not model_ready:
            return None

        should_check_liveness = (not bool(payload.is_uploaded_photo)) or (not allow_uploaded_photo_bypass)
        ai_result = await ai_client.run_pipeline(
            payload.image_base64,
            check_liveness=should_check_liveness,
            request_timeout=3.5,
        )
        if ai_result and ai_result.get("face_detected"):
            emb = ai_result.get("embedding")
            if emb and len(emb) in (128, 512):
                payload.face_vector = emb
                detected_algo = str(
                    ai_result.get("model") or ("arcface_512d" if len(emb) >= 256 else "sface_128d")
                )
                payload.vector_algo = detected_algo
            else:
                detected_algo = None

            if should_check_liveness and "liveness_passed" in ai_result:
                ai_live = bool(ai_result.get("liveness_passed", True))
                ai_score = float(ai_result.get("liveness_score", 1.0))
                if payload.liveness_passed is None:
                    payload.liveness_passed = ai_live
                    payload.liveness_score = ai_score
                else:
                    # Enforce both client-side and server-side anti-spoofing
                    payload.liveness_passed = bool(payload.liveness_passed) and ai_live
                    payload.liveness_score = min(float(payload.liveness_score or 1.0), ai_score)
            elif payload.liveness_passed is None:
                payload.liveness_passed = True
                payload.liveness_score = 1.0
            if ai_result.get("face_count", 1) > 1:
                payload.face_count = ai_result.get("face_count")
            if "quality_score" in ai_result and payload.quality_score is None:
                payload.quality_score = float(ai_result.get("quality_score", 1.0))
            if "quality_issues" in ai_result and payload.quality_issues is None:
                payload.quality_issues = list(ai_result.get("quality_issues") or [])
            return detected_algo
    except Exception as exc:
        logger.warning(f"AI Service feature extraction skipped: {exc}")
    return None


# Track profile IDs already attempted for lazy 128D -> 512D upgrade in this process
_UPGRADE_ATTEMPTED_IDS: set[str] = set()


async def _upgrade_legacy_profiles_to_512d(db: Session) -> int:
    """
    Lazily upgrade any ACTIVE 128D FaceProfile that has a master_photo_url
    to a 512D ArcFace embedding via AI Service so 512D probes can match all users.
    """
    upgraded = 0
    try:
        active_profiles = db.query(FaceProfile).filter(FaceProfile.status == "ACTIVE").all()
        for prof in active_profiles:
            if prof.id in _UPGRADE_ATTEMPTED_IDS:
                continue
            vec = prof.get_encoding_vector()
            if vec and len(vec) >= 256:
                continue
            photo = prof.master_photo_url or ""
            b64_img = photo
            if photo.startswith("http://") or photo.startswith("https://"):
                try:
                    import base64
                    import httpx
                    async with httpx.AsyncClient(timeout=5.0) as client:
                        resp = await client.get(photo)
                        if resp.status_code == 200 and resp.content:
                            b64_img = "data:image/jpeg;base64," + base64.b64encode(resp.content).decode("utf-8")
                except Exception:
                    b64_img = ""

            if not (b64_img.startswith("data:image") or len(b64_img) > 200):
                _UPGRADE_ATTEMPTED_IDS.add(prof.id)
                continue

            _UPGRADE_ATTEMPTED_IDS.add(prof.id)
            ai_res = await ai_client.run_pipeline(b64_img, check_liveness=False)
            if ai_res and ai_res.get("face_detected"):
                emb = ai_res.get("embedding")
                if isinstance(emb, list) and len(emb) == 512:
                    prof.set_encoding_vector(emb)
                    upgraded += 1
        if upgraded > 0:
            db.commit()
            logger.info(f"Auto-upgraded {upgraded} legacy 128D face profile(s) to 512D ArcFace.")
    except Exception as exc:
        logger.debug(f"Legacy profile auto-upgrade skipped: {exc}")
    return upgraded


def _resolve_profile_space_vectors(
    prof: FaceProfile,
    probe_algo: str,
) -> Tuple[Optional[List[float]], List[List[float]], str]:
    """Select compatible (primary, poses, algo) from a FaceProfile matching the probe feature space."""
    prof_algo = prof.get_algorithm() if hasattr(prof, "get_algorithm") else "legacy_128d"
    if probe_algo in ("sface_128d", "arcface_512d"):
        if prof_algo != probe_algo:
            return None, [], prof_algo
        primary = prof.get_encoding_vector()
        poses = prof.get_pose_vectors() if hasattr(prof, "get_pose_vectors") else ([primary] if primary else [])
        return primary, poses, prof_algo

    if probe_algo == "geom_v2_128d":
        if prof_algo == "geom_v2_128d":
            primary = prof.get_encoding_vector()
            poses = prof.get_pose_vectors() if hasattr(prof, "get_pose_vectors") else ([primary] if primary else [])
            return primary, poses, "geom_v2_128d"
        if hasattr(prof, "get_geom_vector"):
            g_vec, g_poses, g_algo = prof.get_geom_vector()
            if g_vec and g_algo == "geom_v2_128d":
                return g_vec, g_poses, "geom_v2_128d"
        return None, [], prof_algo

    # Legacy 128D vector (e.g., backward-compatible tests)
    if prof_algo == "legacy_128d":
        primary = prof.get_encoding_vector()
        poses = prof.get_pose_vectors() if hasattr(prof, "get_pose_vectors") else ([primary] if primary else [])
        return primary, poses, "legacy_128d"
    if hasattr(prof, "get_geom_vector"):
        g_vec, g_poses, g_algo = prof.get_geom_vector()
        if g_vec and g_algo == "legacy_128d":
            return g_vec, g_poses, "legacy_128d"
    return None, [], prof_algo


def _match_face_profile(
    payload: VerifyRequest,
    threshold_val: float,
    db: Session,
    allow_simulation_overrides: bool = False,
) -> Tuple[Optional[User], Optional[FaceProfile], float]:
    """
    Search registered face profiles within the exact matching biometric feature space
    (ArcFace 512D, OpenCV SFace 128D, MediaPipe Canonical 3D Geometry v2, or legacy 128D)
    with calibrated strict thresholds and Top1-vs-Top2 ambiguity rejection.
    """
    user = None
    face_profile = None
    best_similarity = 0.0

    if payload.face_vector and len(payload.face_vector) > 0:
        probe_algo = payload.vector_algo or (
            "arcface_512d" if len(payload.face_vector) >= 256 else "legacy_128d"
        )
        # Strict enterprise operating thresholds per algorithm space:
        # - OpenCV SFace 128D cosine: [0.40, 0.50] (different people ~ [-0.15..0.25], same person ~ 0.45..0.85)
        # - InsightFace ArcFace 512D cosine: [0.52, 0.64]
        # - MediaPipe Canonical 3D Mesh v2 cosine: [0.920, 0.958]
        # - Legacy 128D piecewise L2: [0.76, 0.86]
        effective_512 = round(min(0.64, max(0.52, threshold_val * 0.85)), 3)
        effective_sface = round(min(0.50, max(0.40, threshold_val * 0.70)), 3)
        effective_geom_v2 = round(min(0.958, max(0.920, 0.885 + threshold_val * 0.085)), 4)
        effective_legacy = round(min(0.86, max(0.76, threshold_val * 0.94)), 3)

        # Step 1: pgvector 512D HNSW search (top-2 for ambiguity margin check)
        if probe_algo == "arcface_512d" and len(payload.face_vector) == 512:
            try:
                from app.models.face import PGVECTOR_AVAILABLE
                if PGVECTOR_AVAILABLE and hasattr(FaceProfile, "embedding") and hasattr(FaceProfile.embedding, "cosine_distance"):
                    candidates = (
                        db.query(
                            FaceProfile,
                            (1.0 - FaceProfile.embedding.cosine_distance(payload.face_vector)).label("sim")
                        )
                        .filter(FaceProfile.status == "ACTIVE")
                        .filter(FaceProfile.embedding.isnot(None))
                        .order_by(FaceProfile.embedding.cosine_distance(payload.face_vector))
                        .limit(2)
                        .all()
                    )
                    if candidates and candidates[0][0] and candidates[0][1] is not None:
                        top1_prof = candidates[0][0]
                        sim_score = float(candidates[0][1])
                        top2_sim = 0.0
                        if len(candidates) > 1 and candidates[1][0] and candidates[1][1] is not None:
                            if candidates[1][0].employee_id != top1_prof.employee_id:
                                top2_sim = float(candidates[1][1])
                        margin_ok = (top2_sim == 0.0) or ((sim_score - top2_sim) >= 0.08)
                        if sim_score >= effective_512 and margin_ok:
                            face_profile = top1_prof
                            best_similarity = sim_score
                            user = db.query(User).filter(
                                (User.id == face_profile.user_id) | (User.employee_id == face_profile.employee_id),
                                User.is_deleted == False
                            ).first()
                        elif sim_score >= effective_512 and not margin_ok:
                            logger.warning(
                                f"pgvector ambiguous match rejected: top1={top1_prof.employee_id} ({sim_score:.3f}) "
                                f"vs top2 ({top2_sim:.3f})"
                            )
            except Exception as exc:
                logger.debug(f"pgvector search fallback: {exc}")

        # Step 2: Multi-pose in-memory comparison within exact matching vector space
        if not face_profile:
            if probe_algo == "sface_128d":
                effective_threshold = effective_sface
                min_margin = 0.10
            elif probe_algo == "arcface_512d":
                effective_threshold = effective_512
                min_margin = 0.08
            elif probe_algo == "geom_v2_128d":
                effective_threshold = effective_geom_v2
                min_margin = 0.025
            else:
                effective_threshold = effective_legacy
                min_margin = 0.09

            active_profiles = db.query(FaceProfile).filter(FaceProfile.status == "ACTIVE").all()
            best_prof: Optional[FaceProfile] = None
            second_best_sim = 0.0

            for prof in active_profiles:
                stored_vec, pose_vecs, target_algo = _resolve_profile_space_vectors(prof, probe_algo)
                if not stored_vec:
                    continue
                centroid_sim = compute_face_similarity(payload.face_vector, stored_vec, algo_a=probe_algo, algo_b=target_algo)
                if len(pose_vecs) > 1:
                    best_pose_sim = max(
                        compute_face_similarity(payload.face_vector, pv, algo_a=probe_algo, algo_b=target_algo)
                        for pv in pose_vecs
                    )
                    sim = round(max(centroid_sim, best_pose_sim), 4)
                else:
                    sim = centroid_sim
                if sim > best_similarity:
                    if best_prof is not None and best_prof.employee_id != prof.employee_id:
                        second_best_sim = best_similarity
                    best_similarity = sim
                    best_prof = prof
                elif best_prof is None or prof.employee_id != best_prof.employee_id:
                    if sim > second_best_sim:
                        second_best_sim = sim

            margin_ok = (second_best_sim == 0.0) or ((best_similarity - second_best_sim) >= min_margin)
            if best_prof:
                logger.info(
                    f"Face match [{probe_algo}]: top1={best_prof.employee_id} ({best_similarity:.4f}), "
                    f"top2=({second_best_sim:.4f}), threshold={effective_threshold:.4f}, margin_ok={margin_ok}"
                )
            if best_prof and best_similarity >= effective_threshold and margin_ok:
                face_profile = best_prof
                user = db.query(User).filter(
                    (User.id == face_profile.user_id) | (User.employee_id == face_profile.employee_id),
                    User.is_deleted == False
                ).first()
            elif best_prof and best_similarity >= effective_threshold and not margin_ok:
                logger.warning(
                    f"Ambiguous face match rejected [{probe_algo}]: top1={best_prof.employee_id} ({best_similarity:.4f}) "
                    f"vs top2 ({second_best_sim:.4f})"
                )

    # Step 3: Direct employee_id fallback matching (STRICTLY gated to privileged simulation mode)
    if not user and payload.employee_id and allow_simulation_overrides:
        user = db.query(User).filter(
            User.employee_id == payload.employee_id,
            User.is_deleted == False,
        ).first()
        if user:
            face_profile = db.query(FaceProfile).filter(FaceProfile.user_id == user.id).first()
            best_similarity = (payload.simulated_confidence / 100.0) if payload.simulated_confidence else 0.968

    return user, face_profile, best_similarity


def _calculate_confidence_score(
    simulated_confidence: Optional[float],
    best_similarity: float,
    user_found: bool,
    threshold_val: float,
    allow_simulation_overrides: bool = False,
    probe_algo: str = "legacy_128d",
) -> float:
    """Calculate calibrated confidence percentage reflecting true biometric separation."""
    if simulated_confidence is not None and allow_simulation_overrides:
        return float(simulated_confidence)

    if user_found:
        floor_pct = max(72.0, round(threshold_val * 100.0 + 4.0, 1))
        if probe_algo == "sface_128d":
            span = max(0.0, min(1.0, (best_similarity - 0.38) / 0.42))
            return round(min(99.1, floor_pct + span * (99.1 - floor_pct)), 1)
        if probe_algo == "geom_v2_128d":
            span = max(0.0, min(1.0, (best_similarity - 0.91) / 0.085))
            return round(min(97.5, floor_pct + span * (97.5 - floor_pct)), 1)
        if probe_algo == "arcface_512d":
            span = max(0.0, min(1.0, (best_similarity - 0.50) / 0.36))
            return round(min(99.4, floor_pct + span * (99.4 - floor_pct)), 1)
        span = max(0.0, min(1.0, (best_similarity - 0.72) / 0.28))
        return round(min(98.5, floor_pct + span * (98.5 - floor_pct)), 1)

    if best_similarity > 0.0:
        cap = round(max(15.0, threshold_val * 100.0 - 5.0), 1)
        if probe_algo == "geom_v2_128d":
            # Scale cosine [0.5..0.92] cleanly below threshold
            scaled = max(12.0, (best_similarity - 0.45) / 0.55 * cap)
            return round(min(cap, scaled), 1)
        if probe_algo == "sface_128d":
            scaled = max(10.0, (best_similarity / 0.42) * cap)
            return round(min(cap, scaled), 1)
        return round(min(cap, max(12.0, best_similarity * 100.0)), 1)

    return round(random.uniform(15.0, 26.0), 1)


def _create_throttled_alert(
    *,
    throttle_key: str,
    interval_seconds: float,
    event_code: str,
    alert_type: str,
    description: str,
    door: Door,
    camera: Optional[Camera],
    now: datetime,
    image_base64: Optional[str],
    db: Session,
) -> Tuple[Optional[Alert], bool, bool]:
    """Create or correlate a Phase 2 SLA-tracked Alert if not rate-limited."""
    if not alert_throttler.should_trigger(throttle_key, interval_seconds):
        return None, False, False

    return create_or_correlate_incident(
        db,
        event_code=event_code,
        alert_type=alert_type,
        description=description,
        location=door.location,
        door=door,
        camera_id=camera.id if camera else None,
        camera_name=camera.name if camera else None,
        image_base64=image_base64,
        now=now,
        dedup_window_seconds=120,
        promote_threshold=3,
        commit=False,
    )


async def _broadcast_alert_event(
    alert_obj: Optional[Alert],
    is_new: bool,
    was_promoted: bool,
    now: datetime,
    db: Session,
) -> None:
    """Broadcast ALERT_NEW / ALERT_UPDATED and dispatch external P1/P2 notifications."""
    if not alert_obj:
        return
    try:
        db.refresh(alert_obj)
        payload = serialize_alert(alert_obj, db=db)
        for dt_key in ("timestamp", "last_seen_at", "ack_due_at", "resolve_due_at", "escalated_at", "acknowledged_at", "resolved_at"):
            if isinstance(payload.get(dt_key), datetime):
                payload[dt_key] = payload[dt_key].isoformat()
        payload["title"] = alert_obj.alert_type

        await ws_manager.broadcast({
            "type": "ALERT_NEW" if is_new else "ALERT_UPDATED",
            "data": payload,
        })

        if (is_new and alert_obj.priority in ("P1", "P2")) or was_promoted:
            policy = get_policy_for_priority(db, alert_obj.priority)
            await dispatch_external_channels(
                alert_obj,
                policy.get("channels"),
                event_label="PROMOTED_P2" if was_promoted else f"NEW_{alert_obj.priority}",
            )
    except Exception:
        pass


def _evaluate_access_decision(
    user: Optional[User],
    liveness_ok: bool,
    liveness_score: float,
    confidence: float,
    threshold_val: float,
    payload: VerifyRequest,
    door: Door,
    camera: Optional[Camera],
    db: Session,
    now: datetime,
) -> Tuple[str, str, Optional[str], Optional[str], bool, str, Tuple[Optional[Alert], bool, bool]]:
    """
    Evaluate access outcome, authorization rules, and generate security alert if needed.

    Returns:
        Tuple: (result, user_name, emp_id, dept, door_unlocked, message, (alert, is_new, was_promoted)).
    """
    # Case 1: Unknown Person
    if not user:
        alert_info = _create_throttled_alert(
            throttle_key=f"unknown_{door.id}",
            interval_seconds=UNKNOWN_ALERT_INTERVAL_SECONDS,
            event_code="UNKNOWN",
            alert_type="Người chưa đăng ký",
            description=f"Phát hiện người chưa đăng ký tại {camera.name if camera else 'Camera'}. Cửa {door.name} khóa an toàn.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "UNKNOWN",
            "Người chưa đăng ký (Unknown)",
            None,
            "Khách vãng lai",
            False,
            "Khuôn mặt chưa được đăng ký trong hệ thống. Cửa tiếp tục khóa (Fail-Safe).",
            alert_info,
        )

    # Case 2: Liveness Verification Failed
    if not liveness_ok:
        alert_info = _create_throttled_alert(
            throttle_key=f"liveness_{user.id}_{door.id}",
            interval_seconds=NAMED_ALERT_INTERVAL_SECONDS,
            event_code="SPOOF_ATTEMPT",
            alert_type="Cảnh báo giả mạo (Anti-spoofing FAIL)",
            description=f"Nghi vấn sử dụng ảnh/video giả mạo tài khoản {user.employee_id} - {user.full_name}.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "LIVENESS_FAILED",
            user.full_name,
            user.employee_id,
            user.department,
            False,
            f"Phát hiện ảnh/video giả mạo (Anti-spoofing score: {liveness_score:.2f}). Từ chối mở cửa!",
            alert_info,
        )

    # Case 3: Inactive or Locked User Account
    if user.status != "ACTIVE":
        alert_info = _create_throttled_alert(
            throttle_key=f"user_status_{user.id}_{door.id}",
            interval_seconds=NAMED_ALERT_INTERVAL_SECONDS,
            event_code="INACTIVE_USER",
            alert_type="Tài khoản bị khóa/Chưa kích hoạt",
            description=f"Tài khoản {user.employee_id} - {user.full_name} ({user.status}) cố gắng mở cửa.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "DENIED",
            user.full_name,
            user.employee_id,
            user.department,
            False,
            f"Tài khoản {user.full_name} đang ở trạng thái {user.status}. Không được phép ra/vào.",
            alert_info,
        )

    # Case 4: Unconfirmed Consecutive Frames
    if payload.multi_frame_count is not None and payload.multi_frame_count < MIN_CONSECUTIVE_FRAMES_REQUIRED:
        return (
            "UNCONFIRMED_FRAME",
            user.full_name,
            user.employee_id,
            user.department,
            False,
            f"Nhận diện {user.full_name}, đang tích lũy xác thực liên tục ({payload.multi_frame_count}/{MIN_CONSECUTIVE_FRAMES_REQUIRED} frames).",
            (None, False, False),
        )

    # Case 5: Borderline Confidence / Gray-zone Liveness / Low Biometric Quality (Manual Verify)
    low_quality = (payload.quality_score is not None and payload.quality_score < 0.45)
    if (45.0 <= confidence < (threshold_val * 100.0)) or (0.50 <= liveness_score < 0.65) or low_quality:
        issues_txt = f" [{', '.join(payload.quality_issues)}]" if payload.quality_issues else ""
        alert_info = _create_throttled_alert(
            throttle_key=f"user_manual_{user.id}_{door.id}",
            interval_seconds=NAMED_ALERT_INTERVAL_SECONDS,
            event_code="MANUAL_VERIFY",
            alert_type="Cần xác minh thủ công (Manual Verify)",
            description=f"Nhân viên {user.employee_id} - {user.full_name} cận ngưỡng (Conf {confidence}%, Liveness {liveness_score:.2f}){issues_txt}.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "MANUAL_VERIFY",
            user.full_name,
            user.employee_id,
            user.department,
            False,
            f"Cần xác minh thủ công (Conf {confidence}%, Liveness {liveness_score:.2f}){issues_txt}. Vui lòng nhìn thẳng đủ sáng hoặc liên hệ trực ban.",
            alert_info,
        )

    # Case 6: Check Door Access Rule Authorization
    has_perm, perm_reason = check_user_access_permission(db, user, door)
    if not has_perm:
        alert_info = _create_throttled_alert(
            throttle_key=f"user_unauth_{user.id}_{door.id}",
            interval_seconds=NAMED_ALERT_INTERVAL_SECONDS,
            event_code="UNAUTHORIZED",
            alert_type="Không có quyền ra vào",
            description=f"Nhân viên {user.employee_id} - {user.full_name} không có quyền vào {door.name}: {perm_reason}.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "UNAUTHORIZED",
            user.full_name,
            user.employee_id,
            user.department,
            False,
            f"Đã nhận diện: {user.full_name} ({user.employee_id}) nhưng TỪ CHỐI TRUY CẬP: {perm_reason}.",
            alert_info,
        )

    # Case 7: All Criteria Passed -> Access Granted
    return (
        "GRANTED",
        user.full_name,
        user.employee_id,
        user.department,
        True,
        f"Xác thực thành công! Cấp quyền ra vào qua {door.name}.",
        (None, False, False),
    )


# ─────────────────────────────────────────────────────────────────────────────
# MAIN VERIFICATION ROUTE
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/verify", response_model=VerifyResponse)
async def verify_recognition(
    payload: VerifyRequest,
    current_user: User = Depends(get_current_user_or_service),
    db: Session = Depends(get_db),
) -> Any:
    """
    Execute real-time Face Recognition Access Verification Pipeline.

    Args:
        payload (VerifyRequest): Verification request input with frame/vector.
        current_user (User): Authenticated client entity.
        db (Session): Database session.

    Returns:
        VerifyResponse: Decision details, confidence score, auto-lock duration.
    """
    req_start = time.monotonic()
    now = datetime.now(timezone.utc)

    is_internal_service = getattr(current_user, "id", "") == "internal-service-id"
    is_admin_user = bool(
        getattr(current_user, "is_superuser", False) or normalize_role(current_user.role) == "ADMIN"
    )
    allow_simulation_overrides = is_internal_service or (
        is_admin_user
        and (settings.DEBUG or settings.ALLOW_SIMULATION_RECOGNITION or settings.ENVIRONMENT.lower() == "test")
    )

    # Reject non-privileged callers sending raw spoof/bypass overrides without any biometric input
    if not allow_simulation_overrides:
        if payload.employee_id or payload.simulated_confidence is not None or payload.is_uploaded_photo:
            logger.warning(
                "Blocked privileged simulation flags from non-admin/production caller user_id=%s",
                getattr(current_user, "id", "unknown"),
            )
            payload.employee_id = None
            payload.simulated_confidence = None
            payload.is_uploaded_photo = False

    # 1. Load System Settings & Dynamic Threshold
    sys_settings: Dict[str, Any] = {}
    try:
        setting_rows = db.query(SystemSetting).all()
        for s in setting_rows:
            val = s.value
            sys_settings[s.key] = val.get("value", val) if isinstance(val, dict) else val
    except Exception as exc:
        logger.debug(f"Dynamic settings load error: {exc}")

    requested_thresh = payload.threshold if allow_simulation_overrides else None
    raw_thresh = requested_thresh or sys_settings.get("recognition.threshold") or sys_settings.get("recognition_threshold")
    threshold_val = float(raw_thresh) if raw_thresh is not None else DEFAULT_RECOGNITION_THRESHOLD
    threshold_val = max(0.35, min(0.95, threshold_val))

    # 2. Resolve Target Hardware Devices (Door & Camera)
    door, camera = _resolve_target_devices(payload.door_id, payload.camera_id, db)

    # 3. AI Service Feature Extraction (SFace 128D / ArcFace 512D; health-cached for low latency)
    await _extract_ai_features_if_present(payload, allow_uploaded_photo_bypass=allow_simulation_overrides)
    effective_algo = payload.vector_algo or (
        "arcface_512d" if (payload.face_vector and len(payload.face_vector) >= 256) else "legacy_128d"
    )

    # 4. Multi-Face Fail-Safe Check (throttled + correlated + WS broadcast)
    if payload.face_count and payload.face_count > 1:
        multi_alert, is_new, was_promoted = _create_throttled_alert(
            throttle_key=f"multi_face_{door.id}",
            interval_seconds=UNKNOWN_ALERT_INTERVAL_SECONDS,
            event_code="MULTIPLE_FACES",
            alert_type="Nhiều khuôn mặt đồng thời",
            description=f"Phát hiện {payload.face_count} khuôn mặt tại {camera.name if camera else 'Camera'}.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        if multi_alert:
            db.commit()
            await _broadcast_alert_event(multi_alert, is_new, was_promoted, now, db)
        return VerifyResponse(
            result="MULTIPLE_FACES",
            confidence=0.0,
            user_name="Nhiều người trong khung hình",
            employee_id=None,
            department=None,
            door_id=door.id,
            door_name=door.name,
            camera_id=camera.id if camera else None,
            camera_name=camera.name if camera else "Camera",
            door_unlocked=False,
            auto_lock_seconds=door.unlock_duration or DEFAULT_AUTO_LOCK_SECONDS,
            liveness_passed=False,
            message="Phát hiện nhiều khuôn mặt đồng thời. Cửa tiếp tục khóa.",
            log_id="none",
            timestamp=now.strftime("%H:%M:%S"),
        )

    # 5. Biometric Profile Matching & Confidence Scoring
    matched_user, matched_profile, best_sim = _match_face_profile(
        payload,
        threshold_val,
        db,
        allow_simulation_overrides=allow_simulation_overrides,
    )
    confidence = _calculate_confidence_score(
        payload.simulated_confidence,
        best_sim,
        bool(matched_user),
        threshold_val,
        allow_simulation_overrides=allow_simulation_overrides,
        probe_algo=effective_algo,
    )

    # 6. Anti-spoofing & Liveness Evaluation
    liveness_ok = True
    liveness_score = payload.liveness_score if payload.liveness_score is not None else 0.98
    if payload.liveness_passed is not None:
        liveness_ok = payload.liveness_passed
    elif payload.liveness_score is not None:
        liveness_ok = payload.liveness_score >= 0.60
    if not allow_simulation_overrides and not payload.image_base64 and not payload.face_vector:
        liveness_ok = False
        liveness_score = 0.0

    # 7. Access Rule Evaluation & Decision
    (
        result,
        user_name,
        emp_id,
        dept,
        door_unlocked,
        message,
        alert_info,
    ) = _evaluate_access_decision(
        matched_user,
        liveness_ok,
        liveness_score,
        confidence,
        threshold_val,
        payload,
        door,
        camera,
        db,
        now,
    )
    created_alert, alert_is_new, alert_was_promoted = alert_info

    # 8. Actuate Door Hardware if Granted
    auto_lock_sec = door.unlock_duration or DEFAULT_AUTO_LOCK_SECONDS
    if door_unlocked:
        door.lock_status = "Unlocked"
        door.last_activity = now
        door.last_user_name = user_name

    # 9. Record AccessLog Entry in PostgreSQL
    log = AccessLog(
        timestamp=now,
        user_id=matched_user.id if matched_user else None,
        employee_id=emp_id,
        user_name=user_name,
        department=dept,
        card_type=matched_user.card_number if matched_user else None,
        door_id=door.id,
        door_name=door.name,
        camera_id=camera.id if camera else None,
        camera_name=camera.name if camera else "Camera 01",
        result=result,
        confidence=confidence,
        cosine_score=round(confidence / 100.0, 3),
        face_distance=round(max(0.0, 1.0 - (confidence / 100.0)), 2),
        liveness_passed=liveness_ok,
        liveness_score=liveness_score,
        latency_ms=max(1, int((time.monotonic() - req_start) * 1000)),
        ai_model=(
            "YuNet + SFace 128D" if effective_algo == "sface_128d"
            else "InsightFace ArcFace 512D" if effective_algo == "arcface_512d"
            else "MediaPipe 3D Mesh v2" if effective_algo == "geom_v2_128d"
            else "MediaPipe Landmark 128D"
        ),
        is_unknown=(result == "UNKNOWN"),
        relay_status="SUCCESS" if door_unlocked else "BLOCKED",
    )
    db.add(log)
    db.flush()
    if created_alert is not None:
        created_alert.access_log_id = log.id
    db.commit()
    db.refresh(log)

    time_str = now.strftime("%H:%M:%S")

    # 10. Broadcast WebSocket Events to Clients
    await _broadcast_alert_event(created_alert, alert_is_new, alert_was_promoted, now, db)

    try:
        await ws_manager.broadcast({
            "type": "RECOGNITION_EVENT",
            "data": {
                "log_id": log.id,
                "time": time_str,
                "user_name": user_name,
                "employee_id": emp_id,
                "department": dept,
                "door_id": door.id,
                "door_name": door.name,
                "door_unlocked": door_unlocked,
                "lock_status": door.lock_status,
                "camera_name": camera.name if camera else "Camera",
                "confidence": confidence,
                "result": result,
                "liveness_passed": liveness_ok,
                "auto_lock_seconds": auto_lock_sec,
                "message": message,
            }
        })
        if door_unlocked:
            try:
                from app.services.virtual_door_service import virtual_door_manager
                await virtual_door_manager.unlock(
                    door_id=door.id,
                    door_name=door.name,
                    duration=auto_lock_sec,
                    user_name=user_name,
                    sync_db=False,
                )
            except Exception as exc:
                logger.debug(f"Virtual door unlock trigger failed: {exc}")
    except Exception:
        pass

    return VerifyResponse(
        result=result,
        confidence=confidence,
        user_name=user_name,
        employee_id=emp_id,
        department=dept,
        door_id=door.id,
        door_name=door.name,
        camera_id=camera.id if camera else None,
        camera_name=camera.name if camera else "Camera 01",
        door_unlocked=door_unlocked,
        auto_lock_seconds=auto_lock_sec,
        liveness_passed=liveness_ok,
        message=message,
        log_id=log.id,
        timestamp=time_str,
    )


# ─────────────────────────────────────────────────────────────────────────────
# RECENT LOGS TELEMETRY ROUTE
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/logs")
def get_recognition_logs(
    limit: int = Query(15, ge=1, le=100, description="Max logs to return"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve live stream of recent recognition events from the access_logs table.

    Args:
        limit (int): Maximum number of log records to fetch.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        List[Dict[str, Any]]: List of recent access telemetry logs.
    """
    logs = db.query(AccessLog).order_by(AccessLog.timestamp.desc()).limit(limit).all()
    result = []
    for log_item in logs:
        ts = log_item.timestamp or datetime.now(timezone.utc)
        result.append({
            "id": log_item.id,
            "name": log_item.user_name or "Người không xác định (Unknown)",
            "code": log_item.employee_id or "Chưa đăng ký",
            "dept": log_item.department or "Khách",
            "time": ts.strftime("%H:%M:%S"),
            "location": f"{log_item.camera_name or 'Cam'} • {log_item.door_name or 'Cửa'}",
            "confidence": log_item.confidence or 0.0,
            "status": "GRANTED" if log_item.result == "GRANTED" else "DENIED",
            "isUnknown": log_item.is_unknown or (log_item.result == "UNKNOWN"),
        })
    return result
