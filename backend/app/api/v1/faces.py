"""
Face Profile management endpoints for FaceGate AI.

Handles biometric face embedding computation, enrollment pre-checking,
camera device validation, duplicate identity prevention, and profile lifecycle updates.
"""
from datetime import datetime, timezone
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
from app.core.utils import compute_face_similarity, validate_safe_remote_url
from app.database.session import get_db
from app.integrations.ai_service_client import ai_client
from app.models.audit import AuditLog
from app.models.face import FaceProfile
from app.models.user import User
from app.websocket.manager import ws_manager

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_SIMILARITY_THRESHOLD = 0.60

# Threshold dùng để phát hiện khuôn mặt trùng lặp khi đăng ký mới.
# - Vector 512D (ArcFace): ngưỡng 0.72 (cùng 1 người thường >= 0.65-0.95, khác người < 0.35).
# - Vector 128D (MediaPipe geometric): ngưỡng chặt 0.90 (dist <= 0.225) để tránh chặn nhầm người khác.
DUPLICATE_SIMILARITY_THRESHOLD_512D = 0.72
DUPLICATE_SIMILARITY_THRESHOLD_SFACE = 0.50
DUPLICATE_SIMILARITY_THRESHOLD_GEOM_V2 = 0.96
DUPLICATE_SIMILARITY_THRESHOLD_128D = 0.90
VECTOR_DIMENSION_BOUNDARY = 256   # >= 256 -> deep embedding (512D); < 256 -> 128D (SFace or geometric)

MINIMUM_VECTOR_LENGTH = 16
MINIMUM_QUALITY_SCORE = 0.50
MINIMUM_CAMERA_WIDTH = 640
MINIMUM_CAMERA_HEIGHT = 480
DEFAULT_SAMPLE_COUNT = 30
DEFAULT_QUALITY_SCORE = 0.98

EMPLOYEE_ID_REGEX = re.compile(r"^[A-Za-z]{2,10}-[A-Za-z0-9\-_]{2,26}$")

router = APIRouter()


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
    encoding_vector: List[float]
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
) -> None:
    """Ensure biometric vector is not duplicate of an existing active user in matching vector space."""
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

    for prof in other_profiles:
        prof_algo = prof.get_algorithm() if hasattr(prof, "get_algorithm") else "auto"
        other_vec = prof.get_encoding_vector()
        # If target is geometric v2/legacy and profile is deep CNN, compare against stored secondary geom vector
        if target_algo in ("geom_v2_128d", "legacy_128d") and prof_algo in ("sface_128d", "arcface_512d"):
            g_vec, _, g_algo = prof.get_geom_vector() if hasattr(prof, "get_geom_vector") else (None, [], None)
            if g_vec and (g_algo == target_algo or target_algo == "auto"):
                other_vec = g_vec
                prof_algo = g_algo or prof_algo
            else:
                continue
        elif not other_vec:
            continue

        sim = compute_face_similarity(target_vector, other_vec, algo_a=target_algo, algo_b=prof_algo)
        if sim >= dup_threshold:
            other_user = db.query(User).filter(
                (User.id == prof.user_id) | (User.employee_id == prof.employee_id),
                User.is_deleted == False,
            ).first()
            if not other_user:
                continue
            dup_name = other_user.full_name
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Dữ liệu khuôn mặt bị trùng lặp với nhân sự '{dup_name}' "
                    f"(Mã NV: {prof.employee_id}, Độ tương đồng: {sim * 100:.1f}%). "
                    f"Hệ thống từ chối đăng ký để đảm bảo tính duy nhất của danh tính sinh trắc học!"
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

    # Step 4: Vector content and magnitude validation
    if not payload.encoding_vector or len(payload.encoding_vector) < MINIMUM_VECTOR_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Không đọc được hình ảnh từ camera",
        )

    vector_magnitude = sum(abs(x) for x in payload.encoding_vector)
    if vector_magnitude < 0.001:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Không đọc được hình ảnh từ camera",
        )

    # Step 5: Quality validation
    if payload.quality_score is not None and payload.quality_score < MINIMUM_QUALITY_SCORE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Độ phân giải hình ảnh camera không hợp lệ",
        )

    # Step 5.5: Enterprise Multi-Pose Deep CNN extraction (ArcFace 512D or OpenCV SFace 128D) + parallel GeoV2
    client_geom_vector = list(payload.encoding_vector)
    client_geom_poses = (
        payload.pose_vectors if payload.pose_vectors and len(payload.pose_vectors) > 0 else None
    )
    client_geom_algo = payload.vector_algo or (
        "arcface_512d" if len(client_geom_vector) >= VECTOR_DIMENSION_BOUNDARY else "legacy_128d"
    )

    effective_vector = client_geom_vector
    extracted_pose_vectors: Optional[List[List[float]]] = client_geom_poses
    effective_algo = client_geom_algo

    pose_imgs = [p for p in (payload.pose_images_base64 or []) if p and (p.startswith("data:image") or len(p) > 200)]
    if pose_imgs:
        deep_poses: List[List[float]] = []
        detected_model: Optional[str] = None
        for idx, pose_img in enumerate(pose_imgs[:5]):
            try:
                ai_res = await ai_client.run_pipeline(pose_img, check_liveness=False, min_det_score=0.50)
                if ai_res and ai_res.get("face_detected"):
                    emb = ai_res.get("embedding")
                    if isinstance(emb, list) and len(emb) in (128, 512):
                        model_tag = str(ai_res.get("model") or ("arcface_512d" if len(emb) >= 256 else "sface_128d"))
                        consistency_thresh = 0.30 if len(emb) == 128 else 0.35
                        if deep_poses:
                            if compute_face_similarity(deep_poses[0], emb, algo_a=model_tag, algo_b=model_tag) < consistency_thresh:
                                raise HTTPException(
                                    status_code=status.HTTP_400_BAD_REQUEST,
                                    detail=f"Góc mặt thứ {idx + 1} không khớp với khuôn mặt chính diện. Vui lòng chỉ 1 người quét đủ 5 góc.",
                                )
                        deep_poses.append(emb)
                        detected_model = model_tag
            except HTTPException:
                raise
            except Exception:
                pass
        if deep_poses:
            dim = len(deep_poses[0])
            centroid = [sum(p[i] for p in deep_poses) / len(deep_poses) for i in range(dim)]
            c_norm = math.sqrt(sum(x * x for x in centroid)) or 1.0
            effective_vector = [round(x / c_norm, 6) for x in centroid]
            extracted_pose_vectors = deep_poses
            effective_algo = detected_model or ("arcface_512d" if dim >= 256 else "sface_128d")

    if effective_algo not in ("sface_128d", "arcface_512d"):
        source_photo = payload.image_base64 or payload.master_photo_url
        if source_photo:
            try:
                b64_img = source_photo
                if source_photo.startswith("http://") or source_photo.startswith("https://"):
                    import base64
                    import httpx
                    safe_url = validate_safe_remote_url(source_photo)
                    async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
                        resp = await client.get(safe_url)
                        if resp.status_code == 200 and resp.content and len(resp.content) <= 5 * 1024 * 1024:
                            b64_img = "data:image/jpeg;base64," + base64.b64encode(resp.content).decode("utf-8")
                if b64_img.startswith("data:image") or len(b64_img) > 200:
                    ai_res = await ai_client.run_pipeline(b64_img, check_liveness=False)
                    if ai_res and ai_res.get("face_detected"):
                        emb = ai_res.get("embedding")
                        if isinstance(emb, list) and len(emb) in (128, 512):
                            effective_vector = emb
                            extracted_pose_vectors = [emb]
                            effective_algo = str(ai_res.get("model") or ("arcface_512d" if len(emb) >= 256 else "sface_128d"))
            except Exception:
                pass

    # Step 6: Duplicate identity prevention (matched within same biometric vector space)
    _check_duplicate_face_vector(effective_vector, clean_id, db, target_algo=effective_algo)

    # Step 7: Upsert profile record
    profile = db.query(FaceProfile).filter(FaceProfile.employee_id == clean_id).first()
    now_utc = datetime.now(timezone.utc)
    store_geom_v = client_geom_vector if effective_algo in ("sface_128d", "arcface_512d") else None
    store_geom_p = client_geom_poses if effective_algo in ("sface_128d", "arcface_512d") else None

    if not profile:
        profile = FaceProfile(
            user_id=user.id,
            employee_id=user.employee_id,
            status="ACTIVE",
            quality_score=payload.quality_score or DEFAULT_QUALITY_SCORE,
            samples_count=payload.samples_count or DEFAULT_SAMPLE_COUNT,
            master_photo_url=payload.master_photo_url,
            registered_by=payload.registered_by or "Admin",
            notes=payload.notes,
            registered_at=now_utc,
        )
        profile.set_encoding_vector(
            effective_vector,
            pose_vectors=extracted_pose_vectors,
            algo=effective_algo,
            geom_vector=store_geom_v,
            geom_poses=store_geom_p,
            geom_algo=client_geom_algo if store_geom_v else None,
        )
        db.add(profile)
    else:
        profile.set_encoding_vector(
            effective_vector,
            pose_vectors=extracted_pose_vectors,
            algo=effective_algo,
            geom_vector=store_geom_v,
            geom_poses=store_geom_p,
            geom_algo=client_geom_algo if store_geom_v else None,
        )
        profile.status = "ACTIVE"
        profile.quality_score = payload.quality_score or profile.quality_score
        profile.samples_count = (profile.samples_count or 0) + (payload.samples_count or DEFAULT_SAMPLE_COUNT)
        if payload.master_photo_url:
            profile.master_photo_url = payload.master_photo_url
        profile.updated_at = now_utc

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
            ai_res = await ai_client.run_pipeline(photo, check_liveness=False)
            emb = ai_res.get("embedding") if ai_res and ai_res.get("face_detected") else None
            if isinstance(emb, list) and len(emb) in (128, 512):
                new_algo = str(ai_res.get("model") or ("arcface_512d" if len(emb) >= 256 else "sface_128d"))
                old_vec = prof.get_encoding_vector()
                old_poses = prof.get_pose_vectors() if hasattr(prof, "get_pose_vectors") else []
                prof.set_encoding_vector(
                    emb,
                    pose_vectors=[emb],
                    algo=new_algo,
                    geom_vector=old_vec,
                    geom_poses=old_poses,
                    geom_algo=algo,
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

    db.delete(profile)
    db.commit()
    return {"success": True, "message": f"Đã xóa hồ sơ khuôn mặt của {employee_id}"}
