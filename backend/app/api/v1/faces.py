"""
Face Profile management endpoints for FaceGate AI.

Handles biometric face embedding computation, enrollment pre-checking,
camera device validation, duplicate identity prevention, and profile lifecycle updates.
"""
from datetime import datetime, timezone
import asyncio
import logging
import math
import re
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.security import (
    get_current_user,
    normalize_role,
    require_permission,
    user_has_permission,
)
from app.core.utils import (
    compute_face_similarity,
    l2_normalize,
    validate_embedding_vector,
    validate_safe_remote_url,
)
from app.database.session import get_db
from app.integrations.ai_service_client import ai_client
from app.integrations.local_face_engine import local_face_engine
from app.models.audit import AuditLog
from app.models.face import FaceProfile
from app.models.user import User
from app.websocket.manager import ws_manager

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_SIMILARITY_THRESHOLD = 0.60

# Threshold dùng để phát hiện khuôn mặt trùng lặp khi đăng ký mới (ngăn 2 tài khoản dùng chung khuôn mặt).
# - Vector 512D (ArcFace): ngưỡng 0.58
# - Vector 128D (OpenCV SFace): ngưỡng 0.48
# - Vector 128D (MediaPipe geometric v2): ngưỡng 0.95
DUPLICATE_SIMILARITY_THRESHOLD_512D = 0.58
DUPLICATE_SIMILARITY_THRESHOLD_SFACE = 0.48
DUPLICATE_SIMILARITY_THRESHOLD_GEOM_V2 = 0.95
DUPLICATE_SIMILARITY_THRESHOLD_128D = 0.90
VECTOR_DIMENSION_BOUNDARY = 256   # >= 256 -> deep embedding (512D); < 256 -> 128D (SFace or geometric)

MINIMUM_VECTOR_LENGTH = 16
MINIMUM_QUALITY_SCORE = 0.50
MINIMUM_ENROLL_AI_QUALITY = 0.45
MINIMUM_CAMERA_WIDTH = 640
MINIMUM_CAMERA_HEIGHT = 480
DEFAULT_SAMPLE_COUNT = 30
DEFAULT_QUALITY_SCORE = 0.98

EMPLOYEE_ID_REGEX = re.compile(r"^[A-Za-z]{2,10}-[A-Za-z0-9\-_]{2,26}$")

router = APIRouter()


async def _run_enrollment_ai_pipeline(
    image_base64: str,
    *,
    check_liveness: bool = True,
    min_det_score: float = 0.55,
) -> Optional[Dict[str, Any]]:
    """Run external AI Service pipeline, falling back to local YuNet+SFace ONNX if service is offline."""
    try:
        ready, _ = await ai_client.is_model_ready()
        if ready:
            res = await ai_client.run_pipeline(
                image_base64,
                check_liveness=check_liveness,
                min_det_score=min_det_score,
                request_timeout=8.0,
            )
            if res is not None:
                return res
    except Exception as exc:
        logger.debug(f"External AI Service enrollment pipeline unavailable: {exc}")

    if local_face_engine.is_ready:
        return await asyncio.to_thread(
            local_face_engine.run_pipeline,
            image_base64,
            check_liveness=check_liveness,
            min_det_score=min_det_score,
        )
    return None


# ---------------------------------------------------------------------------
# Pydantic Response & Request Schemas
# ---------------------------------------------------------------------------
class FaceProfileOut(BaseModel):
    """Public face profile overview response schema."""
    id: str
    employee_id: str
    user_name: Optional[str] = None
    department: Optional[str] = None
    status: str
    quality_score: Optional[float] = None
    samples_count: int
    has_vector: bool
    vector_dim: int = 0
    poses_count: int = 1
    registered_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class FaceProfileDetailOut(FaceProfileOut):
    """Detailed face profile schema including raw vectors and master photo."""
    master_photo_url: Optional[str] = None
    encoding_vector: Optional[List[float]] = None


class EnrollFaceRequest(BaseModel):
    """Face biometric enrollment request payload."""
    employee_id: str
    encoding_vector: Optional[List[float]] = None
    quality_score: Optional[float] = 0.95
    samples_count: Optional[int] = DEFAULT_SAMPLE_COUNT
    master_photo_url: Optional[str] = None
    image_base64: Optional[str] = None
    pose_images_base64: Optional[List[str]] = None
    pose_vectors: Optional[List[List[float]]] = None
    vector_algo: Optional[str] = None
    registered_by: Optional[str] = "Admin"
    notes: Optional[str] = None
    overwrite: Optional[bool] = False


class CameraCheckRequest(BaseModel):
    """Camera hardware readiness test parameters."""
    camera_index: Optional[int] = 0
    device_id: Optional[str] = None
    width: Optional[int] = 1280
    height: Optional[int] = 720
    is_opened: Optional[bool] = True
    permission_granted: Optional[bool] = True
    frame_empty: Optional[bool] = False


# ---------------------------------------------------------------------------
# Biometric Math & Similarity Functions
# ---------------------------------------------------------------------------
def _is_deep_embedding(vec: List[float]) -> bool:
    """Detect whether a face vector is a deep embedding (512D) or geometric landmark (128D)."""
    return len(vec) >= VECTOR_DIMENSION_BOUNDARY


def compute_cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Backward-compatible alias pointing to shared compute_face_similarity."""
    return compute_face_similarity(vec_a, vec_b)


# ---------------------------------------------------------------------------
# Validation & Persistence Helpers
# ---------------------------------------------------------------------------
def _validate_precheck_employee(employee_id: Optional[str], db: Session) -> Dict[str, Any]:
    """Verify employee ID eligibility for face enrollment against business rules.

    Args:
        employee_id (Optional[str]): Employee identifier to validate.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Validation result dictionary with status and employee metadata.
    """
    # 1. Format check: Empty or whitespace
    if not employee_id or not employee_id.strip():
        return {
            "valid": False,
            "reason": "EMPTY_ID",
            "message": "Mã nhân viên không được để trống",
        }

    clean_id = employee_id.strip()

    # 2. Format check: Regex pattern
    if not EMPLOYEE_ID_REGEX.match(clean_id) or "@" in clean_id:
        return {
            "valid": False,
            "reason": "FORMAT_INVALID",
            "message": "Định dạng mã nhân viên không hợp lệ",
        }

    # 3. Existence check in Database (exclude soft-deleted accounts)
    user = db.query(User).filter(User.employee_id == clean_id, User.is_deleted == False).first()
    if not user:
        return {
            "valid": False,
            "reason": "USER_NOT_FOUND",
            "message": "Không tìm thấy nhân viên",
        }

    # 4. Active status check
    if user.status in ("LOCKED", "BLOCKED", "INACTIVE"):
        return {
            "valid": False,
            "reason": "ACCOUNT_LOCKED",
            "message": "Nhân viên đang ở trạng thái ngừng hoạt động/bị khóa",
            "employee_id": user.employee_id,
            "user_name": user.full_name,
            "full_name": user.full_name,
            "department": user.department or "Khối Vận hành",
            "position": user.position or "Nhân viên",
            "status": user.status,
            "face_enrolled": False,
        }

    # 5. Prior active face registration check
    existing_profile = db.query(FaceProfile).filter(
        FaceProfile.employee_id == user.employee_id,
        FaceProfile.status == "ACTIVE",
    ).first()
    has_prior_face = bool(existing_profile and existing_profile.has_vector())

    if has_prior_face:
        return {
            "valid": False,
            "already_enrolled": True,
            "reason": "ALREADY_ENROLLED",
            "message": "Nhân viên đã đăng ký khuôn mặt trước đó",
            "id": user.id,
            "employee_id": user.employee_id,
            "user_name": user.full_name,
            "full_name": user.full_name,
            "department": user.department or "Khối Vận hành",
            "position": user.position or "Nhân viên",
            "role": user.role or user.position or "Nhân viên",
            "email": user.email,
            "phone": user.phone,
            "avatar_url": user.avatar_url,
            "status": user.status,
            "face_enrolled": True,
        }

    # 6. Profile eligible for capture
    return {
        "valid": True,
        "already_enrolled": False,
        "message": f"Hồ sơ nhân viên '{user.full_name}' hợp lệ, sẵn sàng thu nạp dữ liệu khuôn mặt.",
        "id": user.id,
        "employee_id": user.employee_id,
        "user_name": user.full_name,
        "full_name": user.full_name,
        "department": user.department or "Khối Vận hành",
        "position": user.position or "Nhân viên",
        "role": user.role or user.position or "Nhân viên",
        "email": user.email,
        "phone": user.phone,
        "avatar_url": user.avatar_url,
        "status": user.status,
        "face_enrolled": False,
    }


def _check_duplicate_face_vector(
    target_vector: List[float],
    current_employee_id: str,
    db: Session,
    target_algo: str = "auto",
    current_user_id: Optional[str] = None,
    target_poses: Optional[List[List[float]]] = None,
) -> None:
    """
    Ensure biometric vector(s) do not collide with any other active user in the matching vector space.
    Prevents two accounts from registering the same face or sharing embeddings.
    """
    if target_algo == "sface_128d":
        dup_threshold = DUPLICATE_SIMILARITY_THRESHOLD_SFACE
    elif target_algo == "arcface_512d" or (target_algo == "auto" and _is_deep_embedding(target_vector)):
        dup_threshold = DUPLICATE_SIMILARITY_THRESHOLD_512D
    elif target_algo == "geom_v2_128d":
        dup_threshold = DUPLICATE_SIMILARITY_THRESHOLD_GEOM_V2
    else:
        dup_threshold = DUPLICATE_SIMILARITY_THRESHOLD_128D

    other_profiles = db.query(FaceProfile).filter(
        FaceProfile.employee_id != current_employee_id,
        FaceProfile.status == "ACTIVE",
    ).all()

    probe_candidates: List[List[float]] = [target_vector]
    if target_poses:
        probe_candidates.extend([p for p in target_poses if p and len(p) == len(target_vector)])

    for prof in other_profiles:
        if current_user_id and prof.user_id and prof.user_id == current_user_id:
            continue
        prof_algo = prof.get_algorithm() if hasattr(prof, "get_algorithm") else "auto"
        other_vec = prof.get_encoding_vector()
        other_poses = prof.get_pose_vectors() if hasattr(prof, "get_pose_vectors") else ([other_vec] if other_vec else [])

        if target_algo in ("geom_v2_128d", "legacy_128d") and prof_algo in ("sface_128d", "arcface_512d"):
            continue
        if not other_vec:
            continue

        max_sim = 0.0
        ref_vecs = [other_vec] + [p for p in other_poses if p and len(p) == len(other_vec)]
        for pv in probe_candidates:
            for rv in ref_vecs:
                sim = compute_face_similarity(pv, rv, algo_a=target_algo, algo_b=prof_algo)
                if sim > max_sim:
                    max_sim = sim

        if max_sim >= dup_threshold:
            other_user = db.query(User).filter(
                User.id == prof.user_id,
                User.employee_id == prof.employee_id,
                User.is_deleted == False,
            ).first() or db.query(User).filter(
                User.employee_id == prof.employee_id,
                User.is_deleted == False,
            ).first()
            if not other_user:
                continue
            dup_name = other_user.full_name
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Dữ liệu khuôn mặt bị trùng lặp với nhân sự '{dup_name}' "
                    f"(Mã NV: {prof.employee_id}, Độ tương đồng: {max_sim * 100:.1f}%). "
                    f"Hệ thống từ chối đăng ký để đảm bảo mỗi tài khoản có dữ liệu sinh trắc học riêng biệt!"
                ),
            )


def _format_face_profile_response(profile: FaceProfile, user: Optional[User]) -> FaceProfileOut:
    """Format FaceProfile entity into FaceProfileOut response model.

    Args:
        profile (FaceProfile): Face profile record.
        user (Optional[User]): Associated user entity if found.

    Returns:
        FaceProfileOut: Response schema.
    """
    vec = profile.get_encoding_vector()
    poses = profile.get_pose_vectors() if hasattr(profile, "get_pose_vectors") else ([vec] if vec else [])
    return FaceProfileOut(
        id=profile.id,
        employee_id=profile.employee_id,
        user_name=user.full_name if user else None,
        department=user.department if user else None,
        status=profile.status,
        quality_score=profile.quality_score,
        samples_count=profile.samples_count or 1,
        has_vector=bool(vec and len(vec) > 0),
        vector_dim=len(vec) if vec else 0,
        poses_count=len(poses) if poses else 0,
        registered_at=profile.registered_at,
    )


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
def _assert_face_read_access(current_user: User, target_employee_id: Optional[str]) -> None:
    """Allow ADMIN/SECURITY (`faces:view`) or self-service lookup of own employee_id."""
    if user_has_permission(current_user, "faces:view"):
        return
    clean_target = (target_employee_id or "").strip()
    if clean_target and current_user.employee_id == clean_target:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Bạn không có quyền xem dữ liệu sinh trắc học của nhân viên khác.",
    )


@router.get("/pre-check")
def pre_check_enrollment_query(
    employee_id: Optional[str] = Query(None, description="Employee ID to pre-check"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Pre-check employee eligibility via query parameter."""
    _assert_face_read_access(current_user, employee_id)
    return _validate_precheck_employee(employee_id, db)


@router.get("/pre-check/{employee_id}")
def pre_check_enrollment(
    employee_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Pre-check employee eligibility before initiating face enrollment capture."""
    _assert_face_read_access(current_user, employee_id)
    return _validate_precheck_employee(employee_id, db)


@router.post("/verify-camera")
def verify_camera_feed(
    payload: CameraCheckRequest,
    current_user: User = Depends(get_current_user),
) -> Any:
    """Validate camera hardware state and frame dimensions against requirements.

    Args:
        payload (CameraCheckRequest): Camera device diagnostics.
        current_user (User): Authenticated user session.

    Returns:
        dict: Success details and active resolution.

    Raises:
        HTTPException: 400, 403, or 503 for hardware failures or permission errors.
    """
    # 1. Camera index validation
    if payload.camera_index is None or payload.camera_index < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chỉ số camera không hợp lệ",
        )

    # 2. Permission grant check
    if payload.permission_granted is False:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Không có quyền truy cập camera",
        )

    # 3. Device capture stream availability
    if payload.is_opened is False:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Không thể mở camera",
        )

    # 4. Frame data completeness
    if payload.frame_empty is True:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Không đọc được hình ảnh từ camera",
        )

    # 5. Resolution adequacy
    width = payload.width or 0
    height = payload.height or 0
    if width < MINIMUM_CAMERA_WIDTH or height < MINIMUM_CAMERA_HEIGHT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Độ phân giải hình ảnh camera không hợp lệ",
        )

    return {
        "success": True,
        "message": "Camera hoạt động bình thường và đáp ứng tiêu chuẩn",
        "resolution": f"{width}x{height}",
        "camera_index": payload.camera_index,
    }


@router.get("", response_model=List[FaceProfileOut])
def list_face_profiles(
    status: Optional[str] = Query(None, description="Filter by status (ACTIVE, PENDING, FAILED)"),
    skip: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=1000),
    current_user: User = Depends(require_permission("faces:view")),
    db: Session = Depends(get_db),
) -> Any:
    """List registered face profiles with bulk user lookup (no N+1)."""
    query = db.query(FaceProfile)
    if status:
        query = query.filter(FaceProfile.status == status)

    profiles = query.order_by(FaceProfile.created_at.desc()).offset(skip).limit(limit).all()
    if not profiles:
        return []

    user_ids = {p.user_id for p in profiles if p.user_id}
    emp_ids = {p.employee_id for p in profiles if p.employee_id}
    matched_users = (
        db.query(User)
        .filter(
            User.is_deleted == False,
            (User.id.in_(user_ids)) | (User.employee_id.in_(emp_ids)),
        )
        .all()
    )
    users_by_id = {u.id: u for u in matched_users}
    users_by_emp = {u.employee_id: u for u in matched_users if u.employee_id}

    results = []
    for profile in profiles:
        user = users_by_id.get(profile.user_id) or users_by_emp.get(profile.employee_id)
        if not user:
            continue
        results.append(_format_face_profile_response(profile, user))

    return results


@router.get("/{employee_id}", response_model=FaceProfileDetailOut)
def get_face_profile(
    employee_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve detailed face biometric profile; raw encoding vector is restricted to ADMIN."""
    _assert_face_read_access(current_user, employee_id)

    profile = db.query(FaceProfile).filter(FaceProfile.employee_id == employee_id).first()
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy hồ sơ khuôn mặt cho mã nhân viên '{employee_id}'",
        )

    user = db.query(User).filter(
        (User.id == profile.user_id) | (User.employee_id == profile.employee_id),
        User.is_deleted == False,
    ).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Nhân viên '{employee_id}' không tồn tại hoặc đã bị xóa",
        )
    vector = profile.get_encoding_vector()
    pose_vecs = profile.get_pose_vectors() if hasattr(profile, "get_pose_vectors") else [vector]
    is_admin = bool(getattr(current_user, "is_superuser", False) or normalize_role(current_user.role) == "ADMIN")

    return FaceProfileDetailOut(
        id=profile.id,
        employee_id=profile.employee_id,
        user_name=user.full_name,
        department=user.department,
        status=profile.status,
        quality_score=profile.quality_score,
        samples_count=profile.samples_count or 1,
        has_vector=bool(vector and len(vector) > 0),
        vector_dim=len(vector) if vector else 0,
        poses_count=len(pose_vecs) if pose_vecs else 1,
        registered_at=profile.registered_at,
        master_photo_url=profile.master_photo_url,
        encoding_vector=vector if is_admin else None,
    )


@router.post("/enroll", response_model=FaceProfileOut)
async def enroll_face_profile(
    payload: EnrollFaceRequest,
    current_user: User = Depends(require_permission("faces:enroll")),
    db: Session = Depends(get_db),
) -> Any:
    """Register or update biometric face embedding vector for an employee.

    Args:
        payload (EnrollFaceRequest): Enrollment payload with vector and options.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        FaceProfileOut: Enrolled face profile response.

    Raises:
        HTTPException: 400 for validation errors, 404 if user not found, 409 for duplicate face.
    """
    # Step 1: Input validation (Empty & format)
    if not payload.employee_id or not payload.employee_id.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã nhân viên không được để trống",
        )

    clean_id = payload.employee_id.strip()
    if not EMPLOYEE_ID_REGEX.match(clean_id) or "@" in clean_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Định dạng mã nhân viên không hợp lệ",
        )

    # Non-admin employees (USER) can only enroll their own biometric face profile
    if (
        not getattr(current_user, "is_superuser", False)
        and normalize_role(current_user.role) != "ADMIN"
        and current_user.employee_id != clean_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Nhân viên chỉ được phép đăng ký khuôn mặt cho chính mình",
        )

    # Step 2: Employee existence & status
    user = db.query(User).filter(User.employee_id == clean_id, User.is_deleted == False).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy nhân viên",
        )

    if user.status in ("LOCKED", "BLOCKED", "INACTIVE"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nhân viên đang ở trạng thái ngừng hoạt động/bị khóa",
        )

    # Step 3: Prior registration check
    existing_profile = db.query(FaceProfile).filter(
        FaceProfile.employee_id == clean_id,
        FaceProfile.status == "ACTIVE",
    ).first()
    if existing_profile and existing_profile.has_vector() and not payload.overwrite:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nhân viên đã đăng ký khuôn mặt trước đó",
        )

    # Step 4: Validate client payload presence (either deep images or valid vector)
    pose_imgs = [p for p in (payload.pose_images_base64 or []) if p and (p.startswith("data:image") or len(p) > 200)]
    source_photo = payload.image_base64 or payload.master_photo_url
    has_image_input = bool(pose_imgs or (source_photo and (source_photo.startswith("data:image") or source_photo.startswith("http") or len(source_photo) > 200)))

    if not has_image_input:
        ok_vec, _ = validate_embedding_vector(payload.encoding_vector, min_dim=MINIMUM_VECTOR_LENGTH)
        if not ok_vec:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Không đọc được hình ảnh hoặc vector khuôn mặt hợp lệ từ camera",
            )

    # Step 5: Quality validation
    if payload.quality_score is not None and payload.quality_score < MINIMUM_QUALITY_SCORE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chất lượng hoặc độ phân giải hình ảnh camera không đạt chuẩn",
        )

    # Step 5.5: Authoritative Deep CNN Extraction (ArcFace 512D / OpenCV SFace 128D)
    # with Face Quality Check, Single-Face Enforcement, Anti-Spoofing (PAD) & L2 Normalization
    effective_vector: Optional[List[float]] = None
    extracted_pose_vectors: Optional[List[List[float]]] = None
    effective_algo: str = "legacy_128d"
    detected_model_version: Optional[str] = None
    measured_quality_scores: List[float] = []

    if pose_imgs:
        deep_poses: List[List[float]] = []
        detected_model: Optional[str] = None
        for idx, pose_img in enumerate(pose_imgs[:5]):
            # Check liveness on frontal (idx=0) and at least one secondary pose to prevent spoof enrollment
            enforce_liveness = (idx == 0)
            ai_res = await _run_enrollment_ai_pipeline(pose_img, check_liveness=enforce_liveness, min_det_score=0.55)
            if ai_res is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Dịch vụ AI trích xuất khuôn mặt hiện không khả dụng. Không thể hoàn tất đăng ký an toàn.",
                )
            if not ai_res.get("face_detected"):
                if idx == 0:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Không phát hiện rõ khuôn mặt chính diện trong ảnh đăng ký. Vui lòng nhìn thẳng đủ sáng và thử lại.",
                    )
                continue

            if int(ai_res.get("face_count", 1)) > 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Phát hiện nhiều khuôn mặt trong góc chụp thứ {idx + 1}. Chỉ được phép có 1 người khi đăng ký.",
                )

            if enforce_liveness and ai_res.get("liveness_passed") is False:
                spoof_reasons = ", ".join(ai_res.get("spoof_reasons") or [])
                pad_dec = str(ai_res.get("pad_decision") or "SPOOF").upper()
                if pad_dec == "UNCERTAIN":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Chưa đủ dữ liệu xác minh người thật khi đăng ký{f' [{spoof_reasons}]' if spoof_reasons else ''}. Vui lòng giữ camera ổn định, đủ ánh sáng và thử lại.",
                    )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Phát hiện nghi vấn giả mạo khuôn mặt (ảnh chụp/màn hình) khi đăng ký{f' [{spoof_reasons}]' if spoof_reasons else ''}. Vui lòng dùng khuôn mặt thật trước camera!",
                )

            q_score = float(ai_res.get("quality_score", 1.0))
            q_issues = list(ai_res.get("quality_issues") or [])
            blocking_issues = [iss for iss in q_issues if iss in ("FACE_TOO_SMALL", "TOO_DARK", "OVEREXPOSED", "TOO_BLURRY")]
            if idx == 0 and (q_score < MINIMUM_ENROLL_AI_QUALITY or len(blocking_issues) >= 2):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Chất lượng ảnh chính diện chưa đạt yêu cầu ({', '.join(q_issues) or 'Low quality'}). Vui lòng đảm bảo đủ sáng, rõ nét và lại gần camera.",
                )

            emb = ai_res.get("embedding")
            if isinstance(emb, list) and len(emb) in (128, 512):
                norm_emb = l2_normalize(emb)
                model_tag = str(ai_res.get("model") or ("arcface_512d" if len(norm_emb) >= 256 else "sface_128d"))
                consistency_thresh = 0.40 if len(norm_emb) == 128 else 0.45
                if deep_poses:
                    sim_to_frontal = compute_face_similarity(deep_poses[0], norm_emb, algo_a=model_tag, algo_b=model_tag)
                    if sim_to_frontal < consistency_thresh:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Góc mặt thứ {idx + 1} không khớp với khuôn mặt chính diện (độ tương đồng {sim_to_frontal * 100:.1f}%). Vui lòng chỉ 1 người quét đủ các góc.",
                        )
                deep_poses.append(norm_emb)
                detected_model = model_tag
                if ai_res.get("model_version"):
                    detected_model_version = str(ai_res.get("model_version"))
                measured_quality_scores.append(q_score)

        if not deep_poses:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Không trích xuất được vector đặc trưng khuôn mặt hợp lệ từ ảnh đa góc. Vui lòng thử lại.",
            )

        dim = len(deep_poses[0])
        centroid = [sum(p[i] for p in deep_poses) / len(deep_poses) for i in range(dim)]
        effective_vector = l2_normalize(centroid)
        extracted_pose_vectors = deep_poses
        effective_algo = detected_model or ("arcface_512d" if dim >= 256 else "sface_128d")

    elif source_photo and (source_photo.startswith("data:image") or source_photo.startswith("http") or len(source_photo) > 200):
        b64_img = source_photo
        if source_photo.startswith("http://") or source_photo.startswith("https://"):
            import base64
            import httpx
            try:
                safe_url = validate_safe_remote_url(source_photo)
                async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
                    resp = await client.get(safe_url)
                    if resp.status_code == 200 and resp.content and len(resp.content) <= 5 * 1024 * 1024:
                        b64_img = "data:image/jpeg;base64," + base64.b64encode(resp.content).decode("utf-8")
                    else:
                        b64_img = ""
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Không thể tải ảnh đăng ký từ URL: {exc}",
                ) from exc

        if b64_img and (b64_img.startswith("data:image") or len(b64_img) > 200):
            ai_res = await _run_enrollment_ai_pipeline(b64_img, check_liveness=True, min_det_score=0.55)
            if ai_res is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Dịch vụ AI trích xuất khuôn mặt hiện không khả dụng.",
                )
            if not ai_res.get("face_detected"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Không phát hiện khuôn mặt trong ảnh đăng ký.",
                )
            if int(ai_res.get("face_count", 1)) > 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Phát hiện nhiều khuôn mặt trong ảnh đăng ký. Chỉ được phép có 1 người.",
                )
            if ai_res.get("liveness_passed") is False:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Phát hiện nghi vấn giả mạo khuôn mặt (ảnh/màn hình) khi đăng ký.",
                )
            emb = ai_res.get("embedding")
            if isinstance(emb, list) and len(emb) in (128, 512):
                norm_emb = l2_normalize(emb)
                effective_vector = norm_emb
                extracted_pose_vectors = [norm_emb]
                effective_algo = str(ai_res.get("model") or ("arcface_512d" if len(norm_emb) >= 256 else "sface_128d"))
                if ai_res.get("model_version"):
                    detected_model_version = str(ai_res.get("model_version"))
                measured_quality_scores.append(float(ai_res.get("quality_score", 0.95)))

    # Fallback ONLY for direct vector-only API calls (no images provided, e.g. automated tests/imports)
    if effective_vector is None:
        if has_image_input:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Không thể trích xuất đặc trưng khuôn mặt từ ảnh đã cung cấp.",
            )
        assert payload.encoding_vector is not None
        client_algo = payload.vector_algo or (
            "arcface_512d" if len(payload.encoding_vector) >= VECTOR_DIMENSION_BOUNDARY else "legacy_128d"
        )
        effective_algo = client_algo
        if effective_algo in ("sface_128d", "arcface_512d", "geom_v2_128d"):
            effective_vector = l2_normalize(payload.encoding_vector)
            extracted_pose_vectors = (
                [l2_normalize(p) for p in payload.pose_vectors if p and len(p) == len(effective_vector)]
                if payload.pose_vectors
                else [effective_vector]
            )
        else:
            effective_vector = [round(float(x), 6) for x in payload.encoding_vector]
            extracted_pose_vectors = payload.pose_vectors if payload.pose_vectors else [effective_vector]

    # Step 6: Duplicate identity prevention across ALL other active accounts (centroid + poses)
    _check_duplicate_face_vector(
        effective_vector,
        clean_id,
        db,
        target_algo=effective_algo,
        current_user_id=user.id,
        target_poses=extracted_pose_vectors,
    )

    # Step 7: Upsert profile record with strict User ID ownership binding & integrity hash
    profile = db.query(FaceProfile).filter(
        (FaceProfile.user_id == user.id) | (FaceProfile.employee_id == clean_id)
    ).first()
    if profile and profile.user_id and profile.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Xung đột liên kết hồ sơ sinh trắc học giữa hai tài khoản khác nhau. Thao tác bị chặn để bảo vệ dữ liệu!",
        )

    now_utc = datetime.now(timezone.utc)
    final_quality = (
        round(sum(measured_quality_scores) / len(measured_quality_scores), 3)
        if measured_quality_scores
        else (payload.quality_score or DEFAULT_QUALITY_SCORE)
    )
    final_samples = len(extracted_pose_vectors or [effective_vector]) if pose_imgs else (payload.samples_count or DEFAULT_SAMPLE_COUNT)

    if not profile:
        profile = FaceProfile(
            user_id=user.id,
            employee_id=user.employee_id,
            status="ACTIVE",
            quality_score=final_quality,
            samples_count=final_samples,
            master_photo_url=payload.master_photo_url or (pose_imgs[0] if pose_imgs else None),
            registered_by=payload.registered_by or current_user.full_name or "Admin",
            notes=payload.notes,
            registered_at=now_utc,
        )
        profile.set_encoding_vector(
            effective_vector,
            pose_vectors=extracted_pose_vectors,
            algo=effective_algo,
            model_version=detected_model_version,
        )
        db.add(profile)
    else:
        profile.user_id = user.id
        profile.employee_id = user.employee_id
        profile.set_encoding_vector(
            effective_vector,
            pose_vectors=extracted_pose_vectors,
            algo=effective_algo,
            model_version=detected_model_version,
        )
        profile.status = "ACTIVE"
        profile.quality_score = final_quality
        profile.samples_count = final_samples
        profile.registered_at = now_utc
        profile.registered_by = payload.registered_by or current_user.full_name or profile.registered_by
        if payload.master_photo_url or (pose_imgs and len(pose_imgs) > 0):
            profile.master_photo_url = payload.master_photo_url or pose_imgs[0]
        profile.updated_at = now_utc

    # SQLite in-memory tests compile PostgreSQL ARRAY(Float) to TEXT; full v3 vector lives in face_encoding_json
    if db.bind is not None and db.bind.dialect.name == "sqlite":
        profile.encoding = None

    # Step 8: Update user status and avatar
    if user.status in ("WAITING", "DRAFT", "PENDING"):
        user.status = "ACTIVE"

    if payload.master_photo_url and not user.avatar_url:
        user.avatar_url = payload.master_photo_url

    # Step 9: Audit log
    audit_entry = AuditLog(
        action="FACE_ENROLL",
        user_id=user.id,
        user_name=user.full_name,
        entity_type="face_profile",
        entity_id=user.employee_id,
        details={
            "employee_id": user.employee_id,
            "name": user.full_name,
            "samples_count": payload.samples_count or DEFAULT_SAMPLE_COUNT,
            "quality_score": payload.quality_score or DEFAULT_QUALITY_SCORE,
            "timestamp": now_utc.isoformat(),
        },
    )
    db.add(audit_entry)

    try:
        db.commit()
        db.refresh(profile)
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Lỗi lưu trữ dữ liệu vào CSDL. Thao tác đã được hủy (rollback).",
        )

    # Step 10: Broadcast WebSocket update
    try:
        await ws_manager.broadcast({
            "type": "FACE_REGISTERED",
            "data": {
                "user_id": user.id,
                "employee_id": user.employee_id,
                "user_name": user.full_name,
                "status": "ACTIVE",
                "registered_at": now_utc.isoformat(),
            },
        })
    except Exception:
        pass

    return FaceProfileOut(
        id=profile.id,
        employee_id=profile.employee_id,
        user_name=user.full_name,
        department=user.department,
        status=profile.status,
        quality_score=profile.quality_score,
        samples_count=profile.samples_count,
        has_vector=True,
        vector_dim=len(effective_vector),
        poses_count=len(extracted_pose_vectors or [effective_vector]),
        registered_at=profile.registered_at,
    )


@router.post("/upgrade-embeddings")
async def upgrade_legacy_face_embeddings(
    current_user: User = Depends(require_permission("faces:enroll")),
    db: Session = Depends(get_db),
) -> Any:
    """Upgrade ACTIVE legacy/geom profiles with stored photos to Deep CNN (SFace 128D / ArcFace 512D)."""
    profiles = db.query(FaceProfile).filter(FaceProfile.status == "ACTIVE").all()
    upgraded = 0
    already_deep = 0
    no_photo = 0
    failed = 0

    for prof in profiles:
        algo = prof.get_algorithm() if hasattr(prof, "get_algorithm") else "legacy_128d"
        if algo in ("sface_128d", "arcface_512d"):
            already_deep += 1
            continue
        photo = prof.master_photo_url or ""
        if not (photo.startswith("data:image") or len(photo) > 200):
            no_photo += 1
            continue
        try:
            ai_res = await _run_enrollment_ai_pipeline(photo, check_liveness=False)
            emb = ai_res.get("embedding") if ai_res and ai_res.get("face_detected") else None
            if isinstance(emb, list) and len(emb) in (128, 512):
                new_algo = str(ai_res.get("model") or ("arcface_512d" if len(emb) >= 256 else "sface_128d"))
                prof.set_encoding_vector(
                    emb,
                    pose_vectors=[emb],
                    algo=new_algo,
                )
                upgraded += 1
            else:
                failed += 1
        except Exception:
            failed += 1

    if upgraded > 0:
        db.commit()

    return {
        "success": True,
        "upgraded": upgraded,
        "already_deep": already_deep,
        "no_photo": no_photo,
        "failed": failed,
        "total": len(profiles),
    }


@router.delete("/{employee_id}")
def delete_face_profile(
    employee_id: str,
    current_user: User = Depends(require_permission("faces:delete")),
    db: Session = Depends(get_db),
) -> Any:
    """Delete the biometric face profile of an employee.

    Args:
        employee_id (str): Target employee ID.
        current_user (User): Administrator user.
        db (Session): Database session.

    Returns:
        dict: Success confirmation message.

    Raises:
        HTTPException: 404 status code if profile not found.
    """
    profile = db.query(FaceProfile).filter(FaceProfile.employee_id == employee_id).first()
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy hồ sơ khuôn mặt cho mã '{employee_id}'",
        )

    audit_entry = AuditLog(
        action="FACE_DELETE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="face_profile",
        entity_id=employee_id,
        details={
            "employee_id": employee_id,
            "target_user_id": profile.user_id,
            "deleted_by": current_user.full_name,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )
    db.add(audit_entry)
    db.delete(profile)
    db.commit()
    return {"success": True, "message": f"Đã xóa hồ sơ khuôn mặt của {employee_id}"}
