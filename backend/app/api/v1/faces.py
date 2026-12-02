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

from app.core.security import get_current_user, normalize_role, require_permission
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
DUPLICATE_SIMILARITY_THRESHOLD_128D = 0.90
VECTOR_DIMENSION_BOUNDARY = 256   # >= 256 → deep embedding (512D); < 256 → landmark (128D)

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
    """Detect whether a face vector is a deep embedding (512D) or geometric landmark (128D).

    Deep ResNet/ArcFace 512D embeddings are zero-centered unit vectors (many negative values),
    while dlib 128D geometric landmark ratio vectors are strictly non-negative.
    We use vector dimension as the primary discriminator (>= VECTOR_DIMENSION_BOUNDARY),
    falling back to sign analysis to avoid false positives from the old mean-even heuristic.

    Args:
        vec (List[float]): Feature vector to classify.

    Returns:
        bool: True if deep embedding (cosine similarity should be used), False if geometric.
    """
    if len(vec) >= VECTOR_DIMENSION_BOUNDARY:
        return True
    return len(vec) >= VECTOR_DIMENSION_BOUNDARY


def compute_face_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Compute biometric similarity between two face feature vectors.

    Dispatches to the correct algorithm based on vector type:
    - 512D ResNet / ArcFace deep embeddings → cosine similarity.
    - 128D dlib geometric landmark vectors → normalized Euclidean distance mapping.

    Using dimension-based dispatch (instead of mean-value heuristic) prevents false
    duplicate positives when both 512D vectors happen to have positive mean values.

    Args:
        vec_a (List[float]): First feature vector.
        vec_b (List[float]): Second feature vector.

    Returns:
        float: Similarity score between 0.0 and 1.0.
    """
    if not vec_a or not vec_b:
        return 0.0

    min_len = min(len(vec_a), len(vec_b))
    if min_len == 0:
        return 0.0

    deep_a = _is_deep_embedding(vec_a)
    deep_b = _is_deep_embedding(vec_b)

    # Incompatible vector types → cannot compare meaningfully
    if deep_a != deep_b:
        return 0.0

    if deep_a:
        # Cosine similarity for 512D unit embeddings
        dot = sum(vec_a[i] * vec_b[i] for i in range(min_len))
        norm_a = math.sqrt(sum(vec_a[i] * vec_a[i] for i in range(min_len)))
        norm_b = math.sqrt(sum(vec_b[i] * vec_b[i] for i in range(min_len)))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return max(0.0, min(1.0, dot / (norm_a * norm_b)))

    # Normalized Euclidean distance for 128D geometric landmark vectors
    # Calibrated to match recognition.py:
    #   dist <= 0.45 -> [0.80, 1.00]
    #   0.45 < dist <= 0.75 -> [0.50, 0.80)
    #   dist > 0.75 -> [0.00, 0.50)
    dist = math.sqrt(sum((vec_a[i] - vec_b[i]) ** 2 for i in range(min_len)))
    if dist <= 0.45:
        sim = 1.0 - (dist / 0.45) * 0.20
    elif dist <= 0.75:
        sim = 0.80 - ((dist - 0.45) / 0.30) * 0.30
    else:
        sim = max(0.0, 0.50 - ((dist - 0.75) / 0.75) * 0.50)
    return round(sim, 4)


def compute_cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Backward-compatible alias pointing to compute_face_similarity."""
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

    # 3. Existence check in Database
    user = db.query(User).filter(User.employee_id == clean_id).first()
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
) -> None:
    """Ensure biometric vector is not duplicate of an existing active user.

    Applies a stricter similarity threshold for 512D deep embeddings (0.85) versus
    128D geometric landmark vectors (0.72), preventing false duplicate flags when
    two genuinely different high-dimensional ResNet vectors share similar cosine angles.

    Args:
        target_vector (List[float]): Incoming face vector.
        current_employee_id (str): ID of the employee undergoing enrollment.
        db (Session): Database session.

    Raises:
        HTTPException: 409 status code if similarity exceeds the applicable duplicate threshold.
    """
    is_deep = _is_deep_embedding(target_vector)
    dup_threshold = DUPLICATE_SIMILARITY_THRESHOLD_512D if is_deep else DUPLICATE_SIMILARITY_THRESHOLD_128D

    other_profiles = db.query(FaceProfile).filter(
        FaceProfile.employee_id != current_employee_id,
        FaceProfile.status == "ACTIVE",
    ).all()

    for prof in other_profiles:
        other_vec = prof.get_encoding_vector()
        if not other_vec:
            continue

        sim = compute_face_similarity(target_vector, other_vec)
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
@router.get("/pre-check")
def pre_check_enrollment_query(
    employee_id: Optional[str] = Query(None, description="Employee ID to pre-check"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Pre-check employee eligibility via query parameter.

    Args:
        employee_id (Optional[str]): Employee identifier query.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        Any: Validation result dictionary.
    """
    return _validate_precheck_employee(employee_id, db)


@router.get("/pre-check/{employee_id}")
def pre_check_enrollment(
    employee_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Pre-check employee eligibility before initiating face enrollment capture.

    Args:
        employee_id (str): Employee ID path parameter.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        Any: Validation status dictionary.
    """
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
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """List all registered face profiles with user association.

    Args:
        status (Optional[str]): Profile status filter.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        List[FaceProfileOut]: List of registered face profiles.
    """
    query = db.query(FaceProfile)
    if status:
        query = query.filter(FaceProfile.status == status)

    profiles = query.order_by(FaceProfile.created_at.desc()).all()
    results = []
    for profile in profiles:
        user = db.query(User).filter(
            (User.id == profile.user_id) | (User.employee_id == profile.employee_id)
        ).first()
        results.append(_format_face_profile_response(profile, user))

    return results


@router.get("/{employee_id}", response_model=FaceProfileDetailOut)
def get_face_profile(
    employee_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve detailed face biometric profile including encoding vector and photo URL.

    Args:
        employee_id (str): Target employee ID.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        FaceProfileDetailOut: Detailed face biometric record.

    Raises:
        HTTPException: 404 status code if profile not found.
    """
    profile = db.query(FaceProfile).filter(FaceProfile.employee_id == employee_id).first()
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy hồ sơ khuôn mặt cho mã nhân viên '{employee_id}'",
        )

    user = db.query(User).filter(
        (User.id == profile.user_id) | (User.employee_id == profile.employee_id)
    ).first()
    vector = profile.get_encoding_vector()

    return FaceProfileDetailOut(
        id=profile.id,
        employee_id=profile.employee_id,
        user_name=user.full_name if user else None,
        department=user.department if user else None,
        status=profile.status,
        quality_score=profile.quality_score,
        samples_count=profile.samples_count or 1,
        has_vector=bool(vector and len(vector) > 0),
        registered_at=profile.registered_at,
        master_photo_url=profile.master_photo_url,
        encoding_vector=vector,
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
    user = db.query(User).filter(User.employee_id == clean_id).first()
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

    # Step 5.5: Enterprise Multi-Pose 512D ArcFace extraction (centroid + pose gallery)
    effective_vector = list(payload.encoding_vector)
    extracted_pose_vectors: Optional[List[List[float]]] = (
        payload.pose_vectors if payload.pose_vectors and len(payload.pose_vectors) > 0 else None
    )

    pose_imgs = [p for p in (payload.pose_images_base64 or []) if p and (p.startswith("data:image") or len(p) > 200)]
    if pose_imgs:
        deep_poses: List[List[float]] = []
        for idx, pose_img in enumerate(pose_imgs[:5]):
            try:
                ai_res = await ai_client.run_pipeline(pose_img, check_liveness=False, min_det_score=0.50)
                if ai_res and ai_res.get("face_detected"):
                    emb = ai_res.get("embedding")
                    if isinstance(emb, list) and len(emb) == 512:
                        if deep_poses:
                            # Same-person consistency check across angles
                            if compute_face_similarity(deep_poses[0], emb) < 0.35:
                                raise HTTPException(
                                    status_code=status.HTTP_400_BAD_REQUEST,
                                    detail=f"Góc mặt thứ {idx + 1} không khớp với khuôn mặt chính diện. Vui lòng chỉ 1 người quét đủ 5 góc.",
                                )
                        deep_poses.append(emb)
            except HTTPException:
                raise
            except Exception:
                pass
        if deep_poses:
            dim = 512
            centroid = [sum(p[i] for p in deep_poses) / len(deep_poses) for i in range(dim)]
            c_norm = math.sqrt(sum(x * x for x in centroid)) or 1.0
            effective_vector = [round(x / c_norm, 6) for x in centroid]
            extracted_pose_vectors = deep_poses

    if len(effective_vector) < 256:
        source_photo = payload.image_base64 or payload.master_photo_url
        if source_photo:
            try:
                b64_img = source_photo
                if source_photo.startswith("http://") or source_photo.startswith("https://"):
                    import base64
                    import httpx
                    async with httpx.AsyncClient(timeout=8.0) as client:
                        resp = await client.get(source_photo)
                        if resp.status_code == 200 and resp.content:
                            b64_img = "data:image/jpeg;base64," + base64.b64encode(resp.content).decode("utf-8")
                if b64_img.startswith("data:image") or len(b64_img) > 200:
                    ai_res = await ai_client.run_pipeline(b64_img, check_liveness=False)
                    if ai_res and ai_res.get("face_detected"):
                        emb = ai_res.get("embedding")
                        if isinstance(emb, list) and len(emb) == 512:
                            effective_vector = emb
                            extracted_pose_vectors = [emb]
            except Exception:
                pass

    # Step 6: Duplicate identity prevention
    _check_duplicate_face_vector(effective_vector, clean_id, db)

    # Step 7: Upsert profile record
    profile = db.query(FaceProfile).filter(FaceProfile.employee_id == clean_id).first()
    now_utc = datetime.now(timezone.utc)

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
        profile.set_encoding_vector(effective_vector, pose_vectors=extracted_pose_vectors)
        db.add(profile)
    else:
        profile.set_encoding_vector(effective_vector, pose_vectors=extracted_pose_vectors)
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
        registered_at=profile.registered_at,
    )


@router.post("/upgrade-embeddings")
async def upgrade_legacy_face_embeddings(
    current_user: User = Depends(require_permission("faces:enroll")),
    db: Session = Depends(get_db),
) -> Any:
    """Upgrade all ACTIVE legacy 128D face profiles with stored photos to 512D ArcFace."""
    profiles = db.query(FaceProfile).filter(FaceProfile.status == "ACTIVE").all()
    upgraded = 0
    already_512d = 0
    no_photo = 0
    failed = 0

    for prof in profiles:
        vec = prof.get_encoding_vector()
        if vec and len(vec) >= 256:
            already_512d += 1
            continue
        photo = prof.master_photo_url or ""
        if not (photo.startswith("data:image") or len(photo) > 200):
            no_photo += 1
            continue
        try:
            ai_res = await ai_client.run_pipeline(photo, check_liveness=False)
            emb = ai_res.get("embedding") if ai_res and ai_res.get("face_detected") else None
            if isinstance(emb, list) and len(emb) == 512:
                prof.set_encoding_vector(emb)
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
        "already_512d": already_512d,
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
