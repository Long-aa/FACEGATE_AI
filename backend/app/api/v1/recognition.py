"""
Face recognition and access verification API endpoints for FaceGate AI.

Standardized 10-Stage Zero-Trust Biometric Access Pipeline:
1. Receive camera frame(s)
2. Face Detection (YuNet / SCRFD; reject 0 faces -> UNKNOWN, >1 faces -> ACCESS_DENIED)
3. Face Quality & Alignment check (size, lighting, blur, pose symmetry)
4. Anti-Spoofing / Liveness Check (Passive PAD + Multi-Frame Temporal PAD) STRICTLY BEFORE identity matching
5. L2-Normalized Deep CNN Face Embedding Extraction (ArcFace 512D / OpenCV SFace 128D)
6. Profile Integrity Verification & Vector-Space-Isolated Comparison (Cosine + L2 Distance + Centroid/Pose Consensus)
7. Strict Similarity Threshold, Low-Confidence Band & Top1-vs-Top2 Margin Verification
8. Strict User ID Ownership, Account Active Status & Door Access Rule Verification
9. Actuate Door & Hardware Relay ONLY when ALL security checks pass (AUTHORIZED)
10. Persist AccessLog telemetry & broadcast real-time WebSocket events (never logging raw biometric vectors)

Canonical Access Statuses:
- AUTHORIZED     : Verified identity, liveness passed, active user, permitted door -> Door unlocked
- UNKNOWN        : No registered face match found -> Door locked (Fail-Safe)
- LOW_CONFIDENCE : Sub-threshold similarity, ambiguous Top1/Top2, or poor image quality -> Door locked
- SPOOF_DETECTED : Presentation attack detected (photo/phone/tablet/video/frozen frame) -> Door locked + P1 Alert
- INACTIVE_USER  : Account locked/inactive/waiting/blocked -> Door locked
- ACCESS_DENIED  : Missing door permission, outside schedule, or multi-face violation -> Door locked
"""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
import logging
import math
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import get_current_user, get_current_user_or_service, normalize_role
from app.core.utils import (
    VIETNAM_TIMEZONE,
    compute_face_similarity,
    compute_l2_distance,
    l2_normalize,
    validate_embedding_vector,
)
from app.database.session import get_db
from app.integrations.ai_service_client import ai_client
from app.integrations.local_face_engine import local_face_engine
from app.models.access_log import AccessLog
from app.models.access_rule import AccessRule
from app.models.alert import Alert
from app.models.camera import Camera
from app.models.door import Door
from app.models.face import FaceProfile, pgvector_ann_supported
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
MIN_LIVENESS_SCORE: float = 0.58
MIN_QUALITY_SCORE: float = 0.45


class _TemporalIdentityTracker:
    """
    Server-side temporal identity consistency tracker (keyed by door_id:camera_id).
    Prevents single-frame false positives or identity flickering between two people.
    """

    def __init__(self, ttl_seconds: float = 6.0, max_window: int = 5) -> None:
        self._lock = threading.Lock()
        self._ttl = ttl_seconds
        self._max_window = max_window
        self._history: Dict[str, Deque[Tuple[float, str, float]]] = {}

    def record_match(self, stream_key: str, employee_id: str, similarity: float) -> int:
        now = time.monotonic()
        with self._lock:
            buf = self._history.setdefault(stream_key, deque(maxlen=self._max_window))
            while buf and (now - buf[0][0]) > self._ttl:
                buf.popleft()
            if buf and buf[-1][1] != employee_id:
                buf.clear()
            buf.append((now, employee_id, similarity))
            return len(buf)

    def reset(self, stream_key: str) -> None:
        with self._lock:
            self._history.pop(stream_key, None)


_temporal_identity_tracker = _TemporalIdentityTracker()


# ─────────────────────────────────────────────────────────────────────────────
# PYDANTIC SCHEMAS
# ─────────────────────────────────────────────────────────────────────────────

class VerifyRequest(BaseModel):
    """Request payload for real-time face verification."""
    camera_id: Optional[str] = Field(None, description="Identifier of the capturing camera")
    door_id: Optional[str] = Field(None, description="Identifier of the target door")
    employee_id: Optional[str] = Field(None, description="Manual employee ID override (simulation only)")
    face_vector: Optional[List[float]] = Field(None, description="Extracted 512D or 128D embedding vector")
    vector_algo: Optional[str] = Field(None, description="Algorithm tag: sface_128d | arcface_512d | geom_v2_128d | legacy_128d")
    image_base64: Optional[str] = Field(None, description="Primary camera frame encoded in base64")
    frames_base64: Optional[List[str]] = Field(None, description="Sequential camera frames for temporal anti-spoofing (PAD)")
    simulated_confidence: Optional[float] = Field(None, description="Simulated confidence score (simulation only)")
    liveness_score: Optional[float] = Field(None, description="Anti-spoofing score [0..1]")
    liveness_passed: Optional[bool] = Field(None, description="Explicit liveness boolean flag")
    active_liveness_verified: Optional[bool] = Field(None, description="Client-side active liveness (random challenge/motion) flag")
    active_challenge_type: Optional[str] = Field(None, description="Completed active challenge type (TURN_LEFT, TURN_RIGHT, LOOK_UP, LOOK_DOWN, BLINK)")
    blink_detected: Optional[bool] = Field(None, description="Whether a natural eye blink was detected")
    motion_metrics: Optional[Dict[str, Any]] = Field(None, description="10-20 frame client landmark temporal motion telemetry")
    threshold: Optional[float] = Field(None, description="Dynamic confidence threshold override (simulation only)")
    multi_frame_count: Optional[int] = Field(None, description="Consecutive confirmed frames counter")
    face_count: Optional[int] = Field(1, description="Number of detected faces in the frame")
    is_uploaded_photo: Optional[bool] = Field(False, description="True for static uploaded photo test")
    quality_score: Optional[float] = Field(None, description="Biometric frame quality score [0..1]")
    quality_issues: Optional[List[str]] = Field(None, description="Detected quality issues (TOO_DARK, TOO_BLURRY, ...)")


class VerifyResponse(BaseModel):
    """Structured response detailing standardized access decision and telemetry."""
    status: str = Field(..., description="Canonical status: AUTHORIZED | UNKNOWN | LOW_CONFIDENCE | SPOOF_DETECTED | INACTIVE_USER | ACCESS_DENIED")
    result: str = Field(..., description="Backward-compatible result code")
    confidence: float
    similarity: float = 0.0
    face_distance: Optional[float] = None
    top1_top2_margin: Optional[float] = None
    user_id: Optional[str] = None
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
    liveness_score: float = 0.0
    pad_decision: str = "REAL"  # REAL | SPOOF | UNCERTAIN
    spoof_reasons: List[str] = []
    quality_score: Optional[float] = None
    quality_issues: List[str] = []
    ai_model: Optional[str] = None
    model_version: Optional[str] = None
    temporal_confirmed_frames: int = 0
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
) -> Dict[str, Any]:
    """
    Stages 2-5 (when camera image is present):
    Invoke external AI Microservice (or local fail-safe OpenCV YuNet+SFace+PAD engine if service offline).
    SECURITY INVARIANT:
    - When `image_base64` is supplied, client-side weak geometric landmarks (`geom_v2_128d`)
      are NEVER allowed to act as a silent fallback for door unlocking.
    - If anti-spoofing fails, no embedding is extracted or used.
    """
    meta: Dict[str, Any] = {
        "image_processed": False,
        "face_detected": None,
        "spoof_reasons": [],
        "pad_decision": None,
        "ai_unavailable": False,
        "detected_algo": None,
        "model_version": None,
    }
    if not payload.image_base64:
        return meta

    should_check_liveness = (not bool(payload.is_uploaded_photo)) or (not allow_uploaded_photo_bypass)
    ai_result: Optional[Dict[str, Any]] = None

    try:
        model_ready, _ = await ai_client.is_model_ready()
        if model_ready:
            ai_result = await ai_client.run_pipeline(
                payload.image_base64,
                check_liveness=should_check_liveness,
                frames_base64=payload.frames_base64,
                motion_metrics=payload.motion_metrics,
                active_liveness_verified=payload.active_liveness_verified,
                request_timeout=4.5,
            )
    except Exception as exc:
        logger.warning(f"External AI Service request failed: {exc}")

    # Local fail-safe Deep CNN + MiniFASNet PAD fallback if external AI service is offline
    if ai_result is None and local_face_engine.is_ready:
        try:
            ai_result = await asyncio.to_thread(
                local_face_engine.run_pipeline,
                payload.image_base64,
                frames_base64=payload.frames_base64,
                check_liveness=should_check_liveness,
                min_det_score=0.55,
                motion_metrics=payload.motion_metrics,
                active_liveness_verified=payload.active_liveness_verified,
            )
        except Exception as exc:
            logger.warning(f"Local fail-safe face engine error: {exc}")
            ai_result = None

    if ai_result is None:
        # Fail-closed: NEVER fall back to weak client MediaPipe geometric landmarks when an image was sent!
        meta["ai_unavailable"] = True
        meta["pad_decision"] = "UNCERTAIN"
        if payload.vector_algo == "geom_v2_128d":
            payload.face_vector = None
        return meta

    meta["image_processed"] = True
    face_detected = bool(ai_result.get("face_detected"))
    meta["face_detected"] = face_detected
    meta["spoof_reasons"] = list(ai_result.get("spoof_reasons") or [])
    if ai_result.get("model"):
        meta["detected_algo"] = str(ai_result.get("model"))
        if not payload.vector_algo or payload.vector_algo == "geom_v2_128d":
            payload.vector_algo = meta["detected_algo"]
    if ai_result.get("model_version"):
        meta["model_version"] = str(ai_result.get("model_version"))

    if "quality_score" in ai_result and payload.quality_score is None:
        payload.quality_score = float(ai_result.get("quality_score", 0.0))
    if "quality_issues" in ai_result and payload.quality_issues is None:
        payload.quality_issues = list(ai_result.get("quality_issues") or [])

    if not face_detected:
        # Clear any client geometric vector so non-face frames can NEVER match a user
        payload.face_vector = None
        meta["pad_decision"] = "UNCERTAIN"
        if not payload.face_count or payload.face_count <= 1:
            payload.face_count = 0
        return meta

    detected_count = int(ai_result.get("face_count", 1))
    if detected_count > 1:
        payload.face_count = detected_count

    # 3-State Server-Side PAD Fusion (REAL | SPOOF | UNCERTAIN)
    if should_check_liveness and ("pad_decision" in ai_result or "liveness_passed" in ai_result):
        ai_live = bool(ai_result.get("liveness_passed", False))
        ai_score = float(ai_result.get("liveness_score", 0.0))
        ai_pad_dec = str(ai_result.get("pad_decision") or ("REAL" if ai_live else "SPOOF")).upper()
        if ai_pad_dec not in ("REAL", "SPOOF", "UNCERTAIN"):
            ai_pad_dec = "REAL" if ai_live else "SPOOF"

        # If client explicitly flagged a hard frozen-landmark spoof, honor SPOOF; otherwise trust server 3-state PAD
        if payload.liveness_passed is False and ai_pad_dec != "REAL":
            final_pad_dec = "SPOOF"
        elif payload.liveness_passed is False and ai_pad_dec == "REAL":
            # Conflicting client freeze vs strong server CNN REAL -> UNCERTAIN (request fresh frames, never blind open)
            final_pad_dec = "UNCERTAIN"
            meta["spoof_reasons"].append("CLIENT_SERVER_LIVENESS_CONFLICT")
        else:
            final_pad_dec = ai_pad_dec

        meta["pad_decision"] = final_pad_dec
        payload.liveness_passed = (final_pad_dec == "REAL")
        payload.liveness_score = ai_score if payload.liveness_score is None else round(min(float(payload.liveness_score), ai_score) if final_pad_dec != "REAL" else ai_score, 4)
    elif payload.liveness_passed is None:
        payload.liveness_passed = bool(allow_uploaded_photo_bypass and payload.is_uploaded_photo)
        payload.liveness_score = 0.99 if payload.liveness_passed else 0.0
        meta["pad_decision"] = "REAL" if payload.liveness_passed else "UNCERTAIN"

    if payload.liveness_passed is False:
        # Security invariant: discard any embedding when PAD != REAL
        payload.face_vector = None
        return meta

    emb = ai_result.get("embedding")
    if isinstance(emb, list) and len(emb) in (128, 512):
        ok_vec, _ = validate_embedding_vector(emb)
        if ok_vec:
            payload.face_vector = l2_normalize(emb)
            detected_algo = str(
                ai_result.get("model") or ("arcface_512d" if len(emb) >= 256 else "sface_128d")
            )
            payload.vector_algo = detected_algo
            meta["detected_algo"] = detected_algo
        else:
            payload.face_vector = None
    else:
        payload.face_vector = None

    return meta


def _fetch_candidate_profiles(
    db: Session,
    probe_vec: List[float],
    probe_algo: str,
    top_k: int = 25,
) -> List[FaceProfile]:
    """
    Use PostgreSQL pgvector HNSW cosine distance (<=>) to narrow candidates in O(log N)
    for 512D ArcFace and 128D SFace when pgvector extension & vector columns exist,
    using a SAVEPOINT (`begin_nested`) so any query fallback never aborts the session
    transaction (`InFailedSqlTransaction`).
    """
    try:
        bind = db.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""
    except Exception:
        dialect_name = ""

    if dialect_name == "postgresql" and pgvector_ann_supported() and probe_algo in ("arcface_512d", "sface_128d"):
        col_name = "embedding" if probe_algo == "arcface_512d" else "embedding_128"
        expected_dim = 512 if probe_algo == "arcface_512d" else 128
        if len(probe_vec) == expected_dim:
            vec_literal = "[" + ",".join(f"{float(v):.6f}" for v in probe_vec) + "]"
            try:
                with db.begin_nested():
                    ann_rows = db.execute(
                        text(
                            f"SELECT id FROM face_profiles "
                            f"WHERE status = 'ACTIVE' AND {col_name} IS NOT NULL "
                            f"ORDER BY {col_name} <=> CAST(:qvec AS vector) "
                            f"LIMIT :top_k"
                        ),
                        {"qvec": vec_literal, "top_k": top_k},
                    ).fetchall()
                    null_rows = db.execute(
                        text(
                            f"SELECT id FROM face_profiles "
                            f"WHERE status = 'ACTIVE' AND {col_name} IS NULL "
                            f"LIMIT 200"
                        )
                    ).fetchall()
                candidate_ids = list({str(r[0]) for r in ann_rows} | {str(r[0]) for r in null_rows})
                if not candidate_ids:
                    return []
                return (
                    db.query(FaceProfile)
                    .filter(FaceProfile.status == "ACTIVE", FaceProfile.id.in_(candidate_ids))
                    .all()
                )
            except Exception as exc:
                logger.debug(f"pgvector HNSW query fallback ({col_name}): {exc}")

    return db.query(FaceProfile).filter(FaceProfile.status == "ACTIVE").all()


def _resolve_profile_space_vectors(
    prof: FaceProfile,
    probe_algo: str,
) -> Tuple[Optional[List[float]], List[List[float]], str]:
    """Select compatible (primary, poses, algo) from a FaceProfile strictly matching the probe feature space."""
    prof_algo = prof.get_algorithm() if hasattr(prof, "get_algorithm") else "legacy_128d"
    if probe_algo in ("sface_128d", "arcface_512d"):
        if prof_algo != probe_algo:
            return None, [], prof_algo
        primary = prof.get_encoding_vector()
        poses = prof.get_pose_vectors() if hasattr(prof, "get_pose_vectors") else ([primary] if primary else [])
        return primary, poses, prof_algo

    if probe_algo == "geom_v2_128d":
        # Strictly refuse to match a deep-enrolled user via geometric fallback
        if prof_algo == "geom_v2_128d":
            primary = prof.get_encoding_vector()
            poses = prof.get_pose_vectors() if hasattr(prof, "get_pose_vectors") else ([primary] if primary else [])
            return primary, poses, "geom_v2_128d"
        return None, [], prof_algo

    if prof_algo == "legacy_128d":
        primary = prof.get_encoding_vector()
        poses = prof.get_pose_vectors() if hasattr(prof, "get_pose_vectors") else ([primary] if primary else [])
        return primary, poses, "legacy_128d"
    return None, [], prof_algo


def _match_face_profile(
    payload: VerifyRequest,
    threshold_val: float,
    db: Session,
    allow_simulation_overrides: bool = False,
) -> Dict[str, Any]:
    """
    Stages 6-7: Compare L2-normalized probe embedding against all integrity-verified ACTIVE FaceProfiles.
    Enforces:
    - Vector space isolation
    - Cryptographic / structural profile integrity validation
    - Cosine similarity threshold + L2 Euclidean distance bound
    - Anti-FAR-inflation centroid + pose consensus (never blind max() across noisy poses)
    - Top1-vs-Top2 ambiguity margin rejection
    - Strict separation between MATCHED, LOW_CONFIDENCE, AMBIGUOUS, and UNKNOWN
    """
    outcome: Dict[str, Any] = {
        "match_state": "UNKNOWN",   # MATCHED | LOW_CONFIDENCE | AMBIGUOUS | UNKNOWN
        "user": None,
        "face_profile": None,
        "best_similarity": 0.0,
        "second_similarity": 0.0,
        "face_distance": None,
        "effective_threshold": threshold_val,
        "candidate_employee_id": None,
    }

    if payload.face_vector and len(payload.face_vector) > 0:
        ok_probe, probe_err = validate_embedding_vector(payload.face_vector)
        if not ok_probe:
            logger.warning(f"Rejected malformed probe face vector: {probe_err}")
            return outcome

        probe_algo = payload.vector_algo or (
            "arcface_512d" if len(payload.face_vector) >= 256 else "legacy_128d"
        )
        probe_vec = (
            l2_normalize(payload.face_vector)
            if probe_algo in ("sface_128d", "arcface_512d", "geom_v2_128d")
            else [float(x) for x in payload.face_vector]
        )

        # Strict access-control operating thresholds per biometric embedding space:
        # - OpenCV SFace 128D cosine: [0.50, 0.62] (empirical genuine 0.66..0.91, impostors < 0.42)
        # - InsightFace ArcFace 512D cosine: [0.55, 0.70]
        # - MediaPipe Canonical 3D Mesh v2 (vector-only legacy): [0.955, 0.975]
        # - Legacy 128D piecewise L2: [0.78, 0.88]
        effective_512 = round(min(0.70, max(0.55, threshold_val * 0.85)), 3)
        effective_sface = round(min(0.62, max(0.50, threshold_val * 0.75)), 3)
        effective_geom_v2 = round(min(0.975, max(0.955, 0.920 + threshold_val * 0.060)), 4)
        effective_legacy = round(min(0.88, max(0.78, threshold_val * 0.94)), 3)

        if probe_algo == "sface_128d":
            effective_threshold = effective_sface
            low_conf_floor = round(max(0.36, effective_threshold - 0.12), 3)
            min_margin = 0.08
        elif probe_algo == "arcface_512d":
            effective_threshold = effective_512
            low_conf_floor = round(max(0.40, effective_threshold - 0.12), 3)
            min_margin = 0.08
        elif probe_algo == "geom_v2_128d":
            effective_threshold = effective_geom_v2
            low_conf_floor = round(effective_threshold - 0.045, 4)
            min_margin = 0.03
        else:
            effective_threshold = effective_legacy
            low_conf_floor = round(effective_threshold - 0.12, 3)
            min_margin = 0.09

        outcome["effective_threshold"] = effective_threshold
        max_l2_dist = math.sqrt(2.0 * max(0.0, 1.0 - effective_threshold)) + 1e-4

        active_profiles = _fetch_candidate_profiles(db, probe_vec, probe_algo)
        best_prof: Optional[FaceProfile] = None
        best_sim = 0.0
        best_l2: Optional[float] = None
        second_best_sim = 0.0

        for prof in active_profiles:
            # Verify stored profile integrity before trusting its vector
            ok_int, int_reason = prof.verify_integrity()
            if not ok_int:
                logger.warning(f"Skipped FaceProfile employee_id={prof.employee_id} due to integrity failure: {int_reason}")
                continue

            stored_vec, pose_vecs, target_algo = _resolve_profile_space_vectors(prof, probe_algo)
            if not stored_vec:
                continue

            centroid_sim = compute_face_similarity(probe_vec, stored_vec, algo_a=probe_algo, algo_b=target_algo)
            if len(pose_vecs) > 1:
                pose_sims = sorted(
                    (compute_face_similarity(probe_vec, pv, algo_a=probe_algo, algo_b=target_algo) for pv in pose_vecs),
                    reverse=True,
                )
                if probe_algo in ("sface_128d", "arcface_512d"):
                    # Anti-FAR-inflation: require centroid support so a stranger cannot pass via 1 outlier pose
                    if centroid_sim >= (effective_threshold - 0.08):
                        sim = round(0.55 * centroid_sim + 0.45 * pose_sims[0], 6)
                    else:
                        sim = round(centroid_sim, 6)
                else:
                    sim = round(max(centroid_sim, pose_sims[0]), 6)
            else:
                sim = round(centroid_sim, 6)

            if sim > best_sim:
                if best_prof is not None and best_prof.employee_id != prof.employee_id:
                    second_best_sim = best_sim
                best_sim = sim
                best_prof = prof
                if probe_algo in ("sface_128d", "arcface_512d"):
                    best_l2 = compute_l2_distance(probe_vec, stored_vec)
                else:
                    best_l2 = round(max(0.0, 1.0 - sim), 4)
            elif best_prof is None or prof.employee_id != best_prof.employee_id:
                if sim > second_best_sim:
                    second_best_sim = sim

        outcome["best_similarity"] = round(best_sim, 4)
        outcome["second_similarity"] = round(second_best_sim, 4)
        outcome["face_distance"] = round(best_l2, 4) if best_l2 is not None else None

        if best_prof is None:
            return outcome

        outcome["candidate_employee_id"] = best_prof.employee_id
        margin_ok = (second_best_sim == 0.0) or ((best_sim - second_best_sim) >= min_margin)
        l2_ok = True
        if probe_algo in ("sface_128d", "arcface_512d") and best_l2 is not None:
            # Allow pose-assisted match when combined sim >= threshold and L2 to closest pose is within bound
            pose_vecs_best = best_prof.get_pose_vectors()
            min_pose_l2 = min((compute_l2_distance(probe_vec, pv) for pv in pose_vecs_best), default=best_l2)
            effective_l2 = min(best_l2, min_pose_l2)
            outcome["face_distance"] = round(effective_l2, 4)
            l2_ok = effective_l2 <= max_l2_dist

        logger.info(
            f"Face match [{probe_algo}]: top1={best_prof.employee_id} (sim={best_sim:.4f}, "
            f"l2={outcome['face_distance']}), top2=({second_best_sim:.4f}), "
            f"threshold={effective_threshold:.4f}, margin_ok={margin_ok}, l2_ok={l2_ok}"
        )

        if best_sim >= effective_threshold and l2_ok and margin_ok:
            # Strict User ID ownership binding check (prevents cross-account confusion)
            if best_prof.user_id:
                user = db.query(User).filter(
                    User.id == best_prof.user_id,
                    User.employee_id == best_prof.employee_id,
                    User.is_deleted == False,
                ).first()
            else:
                user = db.query(User).filter(
                    User.employee_id == best_prof.employee_id,
                    User.is_deleted == False,
                ).first()

            if user:
                ok_owner, owner_err = best_prof.verify_integrity(
                    expected_user_id=user.id,
                    expected_employee_id=user.employee_id,
                )
                if not ok_owner:
                    logger.error(f"Blocked access due to FaceProfile ownership/integrity mismatch ({owner_err}) for {best_prof.employee_id}")
                    outcome["match_state"] = "UNKNOWN"
                    return outcome
                outcome["match_state"] = "MATCHED"
                outcome["user"] = user
                outcome["face_profile"] = best_prof
                return outcome
            else:
                logger.warning(f"Orphan FaceProfile skipped: employee_id={best_prof.employee_id} has no matching active User.")
                return outcome

        if best_sim >= effective_threshold and not margin_ok:
            logger.warning(
                f"Ambiguous face match rejected [{probe_algo}]: top1={best_prof.employee_id} ({best_sim:.4f}) "
                f"vs top2 ({second_best_sim:.4f})"
            )
            outcome["match_state"] = "AMBIGUOUS"
            return outcome

        if low_conf_floor <= best_sim < effective_threshold:
            outcome["match_state"] = "LOW_CONFIDENCE"
            return outcome

        outcome["match_state"] = "UNKNOWN"
        return outcome

    # Direct employee_id simulation fallback (STRICTLY gated to privileged test/debug simulation mode)
    if payload.employee_id and allow_simulation_overrides:
        user = db.query(User).filter(
            User.employee_id == payload.employee_id,
            User.is_deleted == False,
        ).first()
        if user:
            face_profile = db.query(FaceProfile).filter(FaceProfile.user_id == user.id).first()
            sim_val = (payload.simulated_confidence / 100.0) if payload.simulated_confidence else 0.968
            outcome["match_state"] = "MATCHED"
            outcome["user"] = user
            outcome["face_profile"] = face_profile
            outcome["best_similarity"] = round(sim_val, 4)
            outcome["face_distance"] = round(max(0.0, 1.0 - sim_val), 4)
            return outcome

    return outcome


def _calculate_confidence_score(
    simulated_confidence: Optional[float],
    best_similarity: float,
    user_found: bool,
    threshold_val: float,
    allow_simulation_overrides: bool = False,
    probe_algo: str = "legacy_128d",
) -> float:
    """Calculate deterministic calibrated confidence percentage reflecting true biometric separation (no random fakes)."""
    if simulated_confidence is not None and allow_simulation_overrides:
        return round(max(0.0, min(100.0, float(simulated_confidence))), 1)

    if user_found:
        floor_pct = max(75.0, round(threshold_val * 100.0 + 5.0, 1))
        if probe_algo == "sface_128d":
            span = max(0.0, min(1.0, (best_similarity - 0.50) / 0.35))
            return round(min(99.2, floor_pct + span * (99.2 - floor_pct)), 1)
        if probe_algo == "geom_v2_128d":
            span = max(0.0, min(1.0, (best_similarity - 0.95) / 0.05))
            return round(min(97.5, floor_pct + span * (97.5 - floor_pct)), 1)
        if probe_algo == "arcface_512d":
            span = max(0.0, min(1.0, (best_similarity - 0.55) / 0.35))
            return round(min(99.5, floor_pct + span * (99.5 - floor_pct)), 1)
        span = max(0.0, min(1.0, (best_similarity - 0.78) / 0.22))
        return round(min(98.5, floor_pct + span * (98.5 - floor_pct)), 1)

    if best_similarity > 0.0:
        cap = round(max(10.0, threshold_val * 100.0 - 5.0), 1)
        if probe_algo == "geom_v2_128d":
            scaled = max(0.0, (best_similarity - 0.50) / 0.50 * cap)
            return round(min(cap, scaled), 1)
        if probe_algo == "sface_128d":
            scaled = max(0.0, (best_similarity / 0.50) * cap)
            return round(min(cap, scaled), 1)
        return round(min(cap, max(0.0, best_similarity * 100.0)), 1)

    return 0.0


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


async def _create_throttled_alert_async(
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
    """Async variant avoiding event-loop blocking during Redis throttle checks."""
    if not await alert_throttler.async_should_trigger(throttle_key, interval_seconds):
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


async def _evaluate_access_decision(
    *,
    match_outcome: Dict[str, Any],
    liveness_ok: bool,
    pad_decision: str,
    liveness_score: float,
    spoof_reasons: List[str],
    confidence: float,
    threshold_val: float,
    payload: VerifyRequest,
    door: Door,
    camera: Optional[Camera],
    db: Session,
    now: datetime,
    confirmed_frames: int = 0,
) -> Tuple[str, str, str, Optional[str], Optional[str], bool, str, Tuple[Optional[Alert], bool, bool]]:
    """
    Evaluate access outcome strictly following the Zero-Trust Access Pipeline order.

    Returns:
        (canonical_status, result_code, user_name, emp_id, dept, door_unlocked, message, alert_info)
    """
    # ── Stage 4A (HIGHEST SECURITY GATE): Confirmed Anti-Spoofing Rejection ──
    if not liveness_ok and pad_decision == "SPOOF":
        reasons_str = f" [{', '.join(spoof_reasons)}]" if spoof_reasons else ""
        alert_info = await _create_throttled_alert_async(
            throttle_key=f"spoof_{door.id}",
            interval_seconds=UNKNOWN_ALERT_INTERVAL_SECONDS,
            event_code="SPOOF_DETECTED",
            alert_type="Phát hiện giả mạo khuôn mặt (Spoof Detected)",
            description=f"Phát hiện nỗ lực giả mạo bằng ảnh/màn hình/video tại {camera.name if camera else 'Camera'} - {door.name} (Liveness: {liveness_score:.2f}){reasons_str}.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "SPOOF_DETECTED",
            "SPOOF_DETECTED",
            "Cảnh báo giả mạo (Spoof Detected)",
            None,
            "Cảnh báo bảo mật",
            False,
            f"Phát hiện giả mạo khuôn mặt qua ảnh chụp/màn hình/video (Liveness: {liveness_score:.2f}){reasons_str}. Từ chối mở cửa!",
            alert_info,
        )

    # ── Stage 4B: Uncertain PAD (Insufficient / Conflicting Evidence — Fail-Closed, No False P1 Spoof Alarm) ──
    if not liveness_ok and pad_decision == "UNCERTAIN":
        reasons_str = f" [{', '.join(spoof_reasons)}]" if spoof_reasons else ""
        return (
            "LOW_CONFIDENCE",
            "PAD_UNCERTAIN",
            "Đang xác minh người thật...",
            None,
            "Chưa xác thực",
            False,
            f"Chưa đủ dữ liệu xác minh người thật (Liveness: {liveness_score:.2f}){reasons_str}. Vui lòng giữ mặt rõ sáng hoặc cử động nhẹ trước camera.",
            (None, False, False),
        )

    match_state = match_outcome["match_state"]
    user: Optional[User] = match_outcome["user"]
    best_sim: float = float(match_outcome["best_similarity"])
    eff_thresh: float = float(match_outcome["effective_threshold"])

    # ── Stage 7A: Ambiguous Top1 vs Top2 Rejection ──
    if match_state == "AMBIGUOUS":
        alert_info = await _create_throttled_alert_async(
            throttle_key=f"ambiguous_{door.id}",
            interval_seconds=UNKNOWN_ALERT_INTERVAL_SECONDS,
            event_code="LOW_CONFIDENCE",
            alert_type="Nhận diện mơ hồ (Không đủ khoảng cách phân tách)",
            description=f"Kết quả nhận diện cận ngưỡng giữa 2 hồ sơ tại {door.name} (Top1={best_sim:.3f}, Top2={match_outcome['second_similarity']:.3f}). Cửa tiếp tục khóa.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "LOW_CONFIDENCE",
            "UNKNOWN",
            "Không xác định (Mơ hồ danh tính)",
            None,
            "Khách vãng lai",
            False,
            "Khuôn mặt không đủ độ phân tách để xác thực chắc chắn danh tính. Cửa tiếp tục khóa an toàn.",
            alert_info,
        )

    # ── Stage 7B: Sub-Threshold Low-Confidence Rejection ──
    if match_state == "LOW_CONFIDENCE":
        alert_info = await _create_throttled_alert_async(
            throttle_key=f"low_conf_{door.id}",
            interval_seconds=UNKNOWN_ALERT_INTERVAL_SECONDS,
            event_code="LOW_CONFIDENCE",
            alert_type="Độ tin cậy nhận diện thấp (Low Confidence)",
            description=f"Độ tương đồng {best_sim:.3f} chưa đạt ngưỡng bảo mật {eff_thresh:.3f} tại {door.name}. Từ chối mở cửa.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "LOW_CONFIDENCE",
            "LOW_CONFIDENCE",
            "Độ tin cậy chưa đạt (Low Confidence)",
            None,
            "Chưa xác thực",
            False,
            f"Độ tương đồng khuôn mặt ({best_sim * 100:.1f}%) chưa đạt ngưỡng yêu cầu ({eff_thresh * 100:.1f}%). Từ chối mở cửa!",
            alert_info,
        )

    # ── Stage 7C: Unknown / Unregistered Person ──
    if not user or match_state != "MATCHED":
        alert_info = await _create_throttled_alert_async(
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
            "UNKNOWN",
            "Người chưa đăng ký (Unknown)",
            None,
            "Khách vãng lai",
            False,
            "Khuôn mặt chưa được đăng ký trong hệ thống. Cửa tiếp tục khóa (Fail-Safe).",
            alert_info,
        )

    # ── Stage 8A: User Account Status Check (INACTIVE / LOCKED / BLOCKED / WAITING) ──
    if user.status != "ACTIVE":
        alert_info = await _create_throttled_alert_async(
            throttle_key=f"user_status_{user.id}_{door.id}",
            interval_seconds=NAMED_ALERT_INTERVAL_SECONDS,
            event_code="INACTIVE_USER",
            alert_type="Tài khoản bị khóa/Vô hiệu hóa",
            description=f"Tài khoản {user.employee_id} - {user.full_name} ({user.status}) cố gắng mở cửa {door.name}.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "INACTIVE_USER",
            "INACTIVE_USER",
            user.full_name,
            user.employee_id,
            user.department,
            False,
            f"Tài khoản {user.full_name} đang ở trạng thái {user.status}. Không được phép mở cửa.",
            alert_info,
        )

    # ── Stage 8B: Multi-Frame Consecutive Confirmation Gate (Client + Server Temporal Consistency) ──
    effective_frames = confirmed_frames if confirmed_frames > 0 else (
        payload.multi_frame_count if payload.multi_frame_count is not None else MIN_CONSECUTIVE_FRAMES_REQUIRED
    )
    if effective_frames < MIN_CONSECUTIVE_FRAMES_REQUIRED:
        return (
            "LOW_CONFIDENCE",
            "UNCONFIRMED_FRAME",
            user.full_name,
            user.employee_id,
            user.department,
            False,
            f"Nhận diện {user.full_name}, đang tích lũy xác thực liên tục ({effective_frames}/{MIN_CONSECUTIVE_FRAMES_REQUIRED} frames).",
            (None, False, False),
        )

    # ── Stage 8C: Biometric Quality / Gray-Zone Safety Gate ──
    low_quality = (payload.quality_score is not None and payload.quality_score < MIN_QUALITY_SCORE)
    gray_liveness = (MIN_LIVENESS_SCORE <= liveness_score < 0.65)
    if (45.0 <= confidence < (threshold_val * 100.0)) or gray_liveness or low_quality:
        issues_txt = f" [{', '.join(payload.quality_issues)}]" if payload.quality_issues else ""
        alert_info = await _create_throttled_alert_async(
            throttle_key=f"user_manual_{user.id}_{door.id}",
            interval_seconds=NAMED_ALERT_INTERVAL_SECONDS,
            event_code="LOW_CONFIDENCE",
            alert_type="Độ tin cậy / Chất lượng thấp (Cần xác minh)",
            description=f"Nhân viên {user.employee_id} - {user.full_name} chưa đạt chuẩn chất lượng/độ tin cậy (Conf {confidence}%, Liveness {liveness_score:.2f}){issues_txt}.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "LOW_CONFIDENCE",
            "MANUAL_VERIFY",
            user.full_name,
            user.employee_id,
            user.department,
            False,
            f"Chất lượng hình ảnh hoặc độ tin cậy chưa đủ điều kiện mở cửa tự động (Conf {confidence}%, Liveness {liveness_score:.2f}){issues_txt}.",
            alert_info,
        )

    # ── Stage 8D: Door Access Rule & Time-Schedule Authorization ──
    has_perm, perm_reason = check_user_access_permission(db, user, door)
    if not has_perm:
        alert_info = await _create_throttled_alert_async(
            throttle_key=f"user_unauth_{user.id}_{door.id}",
            interval_seconds=NAMED_ALERT_INTERVAL_SECONDS,
            event_code="ACCESS_DENIED",
            alert_type="Không có quyền ra vào",
            description=f"Nhân viên {user.employee_id} - {user.full_name} không có quyền vào {door.name}: {perm_reason}.",
            door=door,
            camera=camera,
            now=now,
            image_base64=payload.image_base64,
            db=db,
        )
        return (
            "ACCESS_DENIED",
            "ACCESS_DENIED",
            user.full_name,
            user.employee_id,
            user.department,
            False,
            f"Đã nhận diện: {user.full_name} ({user.employee_id}) nhưng TỪ CHỐI TRUY CẬP: {perm_reason}.",
            alert_info,
        )

    # ── Stage 9: All Security & Authorization Criteria Passed -> AUTHORIZED ──
    return (
        "AUTHORIZED",
        "GRANTED",
        user.full_name,
        user.employee_id,
        user.department,
        True,
        f"Xác thực thành công! Cấp quyền mở cửa {door.name}.",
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
    Execute standardized 10-stage Face Recognition Access Verification Pipeline.
    Fail-closed by default: door relay is ONLY triggered when status == AUTHORIZED.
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

    # Reject non-privileged callers sending raw simulation/bypass flags
    if not allow_simulation_overrides:
        if payload.employee_id or payload.simulated_confidence is not None or payload.is_uploaded_photo:
            logger.warning(
                "Blocked privileged simulation flags from non-admin/production caller user_id=%s",
                getattr(current_user, "id", "unknown"),
            )
            payload.employee_id = None
            payload.simulated_confidence = None
            payload.is_uploaded_photo = False

    # Stage 1: Load System Settings & Threshold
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
    threshold_val = max(0.45, min(0.95, threshold_val))

    # Resolve Target Hardware Devices (Door & Camera)
    door, camera = _resolve_target_devices(payload.door_id, payload.camera_id, db)

    # Stages 2-5: AI Detection, Quality, Anti-Spoofing (PAD) & Deep CNN Embedding
    ai_meta = await _extract_ai_features_if_present(
        payload,
        allow_uploaded_photo_bypass=allow_simulation_overrides,
    )
    spoof_reasons: List[str] = list(ai_meta.get("spoof_reasons") or [])

    effective_algo = ai_meta.get("detected_algo") or payload.vector_algo or (
        "arcface_512d" if (payload.face_vector and len(payload.face_vector) >= 256) else "legacy_128d"
    )
    model_version = ai_meta.get("model_version") or (
        "insightface_buffalo_l_w600k_r50" if effective_algo == "arcface_512d"
        else "opencv_yunet2023_sface2021" if effective_algo == "sface_128d"
        else effective_algo
    )
    stream_key = f"{door.id}:{camera.id if camera else 'default'}"

    # Multi-Face Fail-Safe Check (Stage 2)
    if payload.face_count and payload.face_count > 1:
        _temporal_identity_tracker.reset(stream_key)
        multi_alert, is_new, was_promoted = await _create_throttled_alert_async(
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
            status="ACCESS_DENIED",
            result="MULTIPLE_FACES",
            confidence=0.0,
            similarity=0.0,
            face_distance=None,
            top1_top2_margin=None,
            user_id=None,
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
            liveness_score=0.0,
            pad_decision="UNCERTAIN",
            spoof_reasons=[],
            quality_score=payload.quality_score,
            quality_issues=list(payload.quality_issues or []),
            ai_model=effective_algo,
            model_version=model_version,
            temporal_confirmed_frames=0,
            message="Phát hiện nhiều khuôn mặt đồng thời. Cửa tiếp tục khóa.",
            log_id="none",
            timestamp=now.strftime("%H:%M:%S"),
        )

    # Stage 4: 3-State Anti-Spoofing & Liveness Gate STRICTLY BEFORE Identity Matching
    raw_pad_decision = str(ai_meta.get("pad_decision") or "").upper()
    if ai_meta.get("ai_unavailable") and payload.image_base64:
        liveness_ok = False
        pad_decision = "UNCERTAIN"
        liveness_score = 0.0
        spoof_reasons.append("AI_ENGINE_UNAVAILABLE")
    elif raw_pad_decision == "UNCERTAIN" and not (payload.image_base64 and ai_meta.get("face_detected") is False):
        liveness_ok = False
        pad_decision = "UNCERTAIN"
        liveness_score = float(payload.liveness_score if payload.liveness_score is not None else 0.5)
    elif payload.liveness_passed is False:
        liveness_ok = False
        pad_decision = "UNCERTAIN" if raw_pad_decision == "UNCERTAIN" else "SPOOF"
        liveness_score = float(payload.liveness_score if payload.liveness_score is not None else 0.0)
        if not spoof_reasons:
            spoof_reasons.append("LIVENESS_CHECK_FAILED")
    elif payload.liveness_score is not None and float(payload.liveness_score) < MIN_LIVENESS_SCORE:
        liveness_ok = False
        pad_decision = "UNCERTAIN" if (raw_pad_decision == "UNCERTAIN" or float(payload.liveness_score) >= 0.45) else "SPOOF"
        liveness_score = float(payload.liveness_score)
        if not spoof_reasons:
            spoof_reasons.append("LOW_LIVENESS_SCORE")
    elif payload.liveness_passed is True:
        liveness_ok = True
        pad_decision = "REAL"
        liveness_score = float(payload.liveness_score if payload.liveness_score is not None else 0.95)
    elif payload.image_base64 and ai_meta.get("image_processed") and ai_meta.get("face_detected") is False:
        # No face detected in camera frame -> treat as UNKNOWN (not spoof)
        liveness_ok = True
        pad_decision = "UNCERTAIN"
        liveness_score = 0.0
    elif not allow_simulation_overrides and not payload.image_base64 and not payload.face_vector:
        liveness_ok = False
        pad_decision = "SPOOF"
        liveness_score = 0.0
        spoof_reasons.append("MISSING_BIOMETRIC_INPUT")
    else:
        # Direct vector-only API calls (e.g., unit tests or internal telemetry) with no explicit liveness flag
        liveness_ok = True
        pad_decision = "REAL"
        liveness_score = float(payload.liveness_score if payload.liveness_score is not None else 0.95)

    # Stages 6-7: Biometric Profile Matching ONLY if PAD == REAL!
    if liveness_ok:
        match_outcome = _match_face_profile(
            payload,
            threshold_val,
            db,
            allow_simulation_overrides=allow_simulation_overrides,
        )
    else:
        _temporal_identity_tracker.reset(stream_key)
        match_outcome = {
            "match_state": "SPOOF_BLOCKED" if pad_decision == "SPOOF" else "PAD_UNCERTAIN",
            "user": None,
            "face_profile": None,
            "best_similarity": 0.0,
            "second_similarity": 0.0,
            "face_distance": None,
            "effective_threshold": threshold_val,
            "candidate_employee_id": None,
        }

    matched_user: Optional[User] = match_outcome["user"]
    best_sim: float = float(match_outcome["best_similarity"])
    second_sim: float = float(match_outcome["second_similarity"])
    face_dist: Optional[float] = match_outcome["face_distance"]
    top1_top2_margin: Optional[float] = (
        round(best_sim - second_sim, 4) if (best_sim > 0.0 and second_sim > 0.0) else None
    )

    # Server-side Temporal Identity Consistency for live camera streams
    temporal_confirmed_frames = 0
    if matched_user and liveness_ok:
        if payload.image_base64 and not payload.is_uploaded_photo:
            server_count = _temporal_identity_tracker.record_match(stream_key, matched_user.employee_id, best_sim)
            if payload.multi_frame_count is not None:
                temporal_confirmed_frames = min(int(payload.multi_frame_count), server_count) if not allow_simulation_overrides else int(payload.multi_frame_count)
            else:
                temporal_confirmed_frames = server_count
        else:
            temporal_confirmed_frames = (
                int(payload.multi_frame_count)
                if payload.multi_frame_count is not None
                else MIN_CONSECUTIVE_FRAMES_REQUIRED
            )
    else:
        _temporal_identity_tracker.reset(stream_key)

    confidence = _calculate_confidence_score(
        payload.simulated_confidence,
        best_sim,
        bool(matched_user),
        threshold_val,
        allow_simulation_overrides=allow_simulation_overrides,
        probe_algo=effective_algo,
    )

    # Stage 8: Full Access Decision Evaluation
    (
        canonical_status,
        result,
        user_name,
        emp_id,
        dept,
        door_unlocked,
        message,
        alert_info,
    ) = await _evaluate_access_decision(
        match_outcome=match_outcome,
        liveness_ok=liveness_ok,
        pad_decision=pad_decision,
        liveness_score=liveness_score,
        spoof_reasons=spoof_reasons,
        confidence=confidence,
        threshold_val=threshold_val,
        payload=payload,
        door=door,
        camera=camera,
        db=db,
        now=now,
        confirmed_frames=temporal_confirmed_frames,
    )
    created_alert, alert_is_new, alert_was_promoted = alert_info

    # Final Zero-Trust Hard Guard: NEVER unlock door unless canonical_status == AUTHORIZED
    if canonical_status != "AUTHORIZED":
        door_unlocked = False

    # Stage 9: Actuate Door Hardware ONLY if AUTHORIZED
    auto_lock_sec = door.unlock_duration or DEFAULT_AUTO_LOCK_SECONDS
    if door_unlocked:
        door.lock_status = "Unlocked"
        door.last_activity = now
        door.last_user_name = user_name

    # Stage 10: Record AccessLog Entry in PostgreSQL with real similarity/distance telemetry
    notes_parts = [f"status={canonical_status}", f"pad={pad_decision}"]
    if spoof_reasons:
        notes_parts.append(f"spoof={','.join(spoof_reasons)}")
    if payload.quality_issues:
        notes_parts.append(f"quality={','.join(payload.quality_issues)}")

    ai_model_label = (
        "YuNet + SFace 128D" if effective_algo == "sface_128d"
        else "InsightFace ArcFace 512D" if effective_algo == "arcface_512d"
        else "MediaPipe 3D Mesh v2" if effective_algo == "geom_v2_128d"
        else "Legacy 128D"
    )

    log = AccessLog(
        timestamp=now,
        user_id=matched_user.id if (matched_user and canonical_status != "SPOOF_DETECTED") else None,
        employee_id=emp_id,
        user_name=user_name,
        department=dept,
        card_type=matched_user.card_number if (matched_user and canonical_status != "SPOOF_DETECTED") else None,
        door_id=door.id,
        door_name=door.name,
        camera_id=camera.id if camera else None,
        camera_name=camera.name if camera else "Camera 01",
        result=result,
        confidence=confidence,
        cosine_score=round(best_sim, 4),
        face_distance=round(face_dist, 4) if face_dist is not None else round(max(0.0, 1.0 - best_sim), 4),
        liveness_passed=liveness_ok,
        liveness_score=round(liveness_score, 4),
        latency_ms=max(1, int((time.monotonic() - req_start) * 1000)),
        ai_model=ai_model_label,
        is_unknown=(canonical_status == "UNKNOWN"),
        relay_status="SUCCESS" if door_unlocked else "BLOCKED",
        notes="; ".join(notes_parts),
    )
    db.add(log)
    db.flush()
    if created_alert is not None:
        created_alert.access_log_id = log.id
    db.commit()
    db.refresh(log)

    time_str = now.strftime("%H:%M:%S")

    # Broadcast WebSocket Events
    await _broadcast_alert_event(created_alert, alert_is_new, alert_was_promoted, now, db)

    try:
        await ws_manager.broadcast({
            "type": "RECOGNITION_EVENT",
            "data": {
                "log_id": log.id,
                "time": time_str,
                "user_id": matched_user.id if (matched_user and canonical_status != "SPOOF_DETECTED") else None,
                "user_name": user_name,
                "employee_id": emp_id,
                "department": dept,
                "door_id": door.id,
                "door_name": door.name,
                "door_unlocked": door_unlocked,
                "lock_status": door.lock_status,
                "camera_name": camera.name if camera else "Camera",
                "confidence": confidence,
                "similarity": round(best_sim, 4),
                "status": canonical_status,
                "result": result,
                "liveness_passed": liveness_ok,
                "liveness_score": round(liveness_score, 4),
                "pad_decision": pad_decision,
                "spoof_reasons": spoof_reasons,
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
        status=canonical_status,
        result=result,
        confidence=confidence,
        similarity=round(best_sim, 4),
        face_distance=round(face_dist, 4) if face_dist is not None else None,
        top1_top2_margin=top1_top2_margin,
        user_id=matched_user.id if (matched_user and canonical_status != "SPOOF_DETECTED") else None,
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
        liveness_score=round(liveness_score, 4),
        pad_decision=pad_decision,
        spoof_reasons=spoof_reasons,
        quality_score=payload.quality_score,
        quality_issues=list(payload.quality_issues or []),
        ai_model=ai_model_label,
        model_version=model_version,
        temporal_confirmed_frames=temporal_confirmed_frames,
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
    """Retrieve live stream of recent recognition events from the access_logs table."""
    logs = db.query(AccessLog).order_by(AccessLog.timestamp.desc()).limit(limit).all()
    result = []
    for log_item in logs:
        ts = log_item.timestamp or datetime.now(timezone.utc)
        res_upper = (log_item.result or "").upper()
        is_authorized = res_upper in ("GRANTED", "AUTHORIZED")
        result.append({
            "id": log_item.id,
            "name": log_item.user_name or "Người không xác định (Unknown)",
            "code": log_item.employee_id or "Chưa đăng ký",
            "dept": log_item.department or "Khách",
            "time": ts.strftime("%H:%M:%S"),
            "location": f"{log_item.camera_name or 'Cam'} • {log_item.door_name or 'Cửa'}",
            "confidence": log_item.confidence or 0.0,
            "status": "GRANTED" if is_authorized else "DENIED",
            "result": log_item.result,
            "isUnknown": log_item.is_unknown or (res_upper == "UNKNOWN"),
        })
    return result
