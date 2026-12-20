"""
User management endpoints for FaceGate AI.
Provides complete user CRUD, searching, filtering, role assignment,
door access permission synchronization, status toggling, and access telemetry history.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import math
import re
from typing import Any, List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import (
    get_current_active_admin,
    get_current_user,
    get_password_hash,
    require_permission,
    revoke_user_sessions,
    user_has_permission,
)
from app.database.session import get_db
from app.models.access_log import AccessLog
from app.models.access_rule import AccessRule
from app.models.audit import AuditLog
from app.models.door import Door
from app.models.face import FaceProfile
from app.models.user import Role, User
from app.websocket.manager import ws_manager
from app.schemas.common import (
    UserCreate,
    UserListResponse,
    UserOut,
    UserStatusUpdate,
    UserUpdate,
)

router = APIRouter()

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS & CONFIGURATION
# ─────────────────────────────────────────────────────────────────────────────

MIN_FULL_NAME_LENGTH: int = 2
DEFAULT_PAGE_SIZE: int = 5
MAX_PAGE_SIZE: int = 100
ROOT_ADMIN_EMPLOYEE_ID: str = "EMP-0001"
VALID_USER_STATUSES: tuple[str, ...] = ("ACTIVE", "WAITING", "DRAFT", "LOCKED", "INACTIVE", "BLOCKED")
ENTERPRISE_EMAIL_REGEX = re.compile(
    r"^[A-Za-z0-9._%+\-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$"
)


def _validate_and_normalize_email(
    raw_email: Optional[str],
    db: Session,
    *,
    exclude_user_id: Optional[str] = None,
) -> Optional[str]:
    """Validate corporate/standard email format (including multi-level domains) and ensure uniqueness."""
    cleaned = raw_email.strip().lower() if raw_email and raw_email.strip() else None
    if not cleaned:
        return None
    if not ENTERPRISE_EMAIL_REGEX.match(cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Email '{cleaned}' không đúng định dạng (VD: ten@company.com.vn, ten@facegate.ai).",
        )
    dup_query = db.query(User).filter(func.lower(User.email) == cleaned)
    if exclude_user_id:
        dup_query = dup_query.filter(User.id != exclude_user_id, User.is_deleted == False)
    if dup_query.first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Email '{cleaned}' đã được sử dụng.",
        )
    return cleaned


# ─────────────────────────────────────────────────────────────────────────────
# HELPER & SERIALIZATION FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────────

def _format_user_response(user: User) -> UserOut:
    """
    Transform a User ORM instance into the standardized UserOut schema.

    Args:
        user (User): Database User entity.

    Returns:
        UserOut: Validated Pydantic output model.
    """
    has_face = bool(user.face_profile and user.face_profile.status == "ACTIVE")
    reg_date = user.created_at.strftime("%d/%m/%Y") if user.created_at else ""

    access_areas: List[str] = []
    if user.access_rules:
        access_areas = [r.door.name for r in user.access_rules if r.door and r.is_active]

    avatar = user.avatar_url or (user.face_profile.master_photo_url if user.face_profile else None)

    return UserOut(
        id=user.id,
        employee_id=user.employee_id,
        full_name=user.full_name,
        email=user.email,
        phone=user.phone,
        department=user.department,
        position=user.position,
        role=user.role,
        status=user.status,
        card_number=user.card_number,
        avatar_url=avatar,
        access_areas=access_areas,
        has_face_profile=has_face,
        face_status="ok" if has_face else "missing",
        registered_date=reg_date,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


def _sync_user_access_areas(
    user: User,
    access_areas: List[str],
    db: Session,
    replace_existing: bool = True,
) -> None:
    """
    Synchronize user access permissions across designated doors.

    Args:
        user (User): The target user entity.
        access_areas (List[str]): List of door names, door IDs or codes.
        db (Session): Database session.
        replace_existing (bool): If True, clear old rules prior to synchronization.
    """
    if replace_existing:
        db.query(AccessRule).filter(AccessRule.user_id == user.id).delete(synchronize_session=False)

    if not access_areas:
        return

    all_doors = db.query(Door).filter(Door.is_deleted == False).all()
    existing_codes = {(d.door_code or "").strip().upper() for d in all_doors if d.door_code}
    next_door_num = len(all_doors) + 1

    for area_name in access_areas:
        name_clean = (area_name or "").strip()
        if not name_clean:
            continue
        matched_door = next(
            (
                d for d in all_doors
                if (d.name or "").strip().lower() == name_clean.lower()
                or d.id == name_clean
                or (d.door_code or "").strip().lower() == name_clean.lower()
            ),
            None,
        )

        if not matched_door:
            door_code = f"D-{next_door_num:03d}"
            while door_code.upper() in existing_codes:
                next_door_num += 1
                door_code = f"D-{next_door_num:03d}"
            existing_codes.add(door_code.upper())
            next_door_num += 1

            matched_door = Door(
                door_code=door_code,
                name=name_clean,
                location="Khu vực tòa nhà",
                door_type="entrance",
                status="Online",
                lock_status="Locked",
            )
            db.add(matched_door)
            db.flush()
            all_doors.append(matched_door)

        rule = AccessRule(
            name=f"Quyền {matched_door.name} - {user.full_name}",
            user_id=user.id,
            door_id=matched_door.id,
            start_time="00:00:00",
            end_time="23:59:59",
            allowed_days=[1, 2, 3, 4, 5, 6, 7],
            is_active=True,
        )
        db.add(rule)


# ─────────────────────────────────────────────────────────────────────────────
# USER API ROUTES
# ─────────────────────────────────────────────────────────────────────────────

@router.get("", response_model=UserListResponse)
def list_users(
    q: Optional[str] = Query(None, description="Search keyword in name, employee ID, or email"),
    department: Optional[str] = Query(None, description="Filter by department name"),
    status: Optional[str] = Query(None, description="Filter by status (ACTIVE, WAITING, DRAFT, LOCKED)"),
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="Items per page"),
    current_user: User = Depends(require_permission("users:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve paginated user list with search and multi-criteria filters.

    Args:
        q (Optional[str]): Keyword query.
        department (Optional[str]): Department filter.
        status (Optional[str]): User account status.
        page (int): Page index (1-based).
        limit (int): Number of records per page.
        current_user (User): Current authenticated operator.
        db (Session): Database session.

    Returns:
        UserListResponse: Paginated user items and total counter.
    """
    query = db.query(User).filter(User.is_deleted == False)

    if q and q.strip():
        search_pattern = f"%{q.strip()}%"
        query = query.filter(
            or_(
                User.full_name.ilike(search_pattern),
                User.employee_id.ilike(search_pattern),
                User.email.ilike(search_pattern),
            )
        )

    if department and department.strip():
        dept_pattern = f"%{department.strip()}%"
        query = query.filter(
            or_(
                User.department == department,
                User.department.ilike(dept_pattern),
            )
        )

    if status and status.strip():
        query = query.filter(User.status == status.strip())

    total_count = query.count()
    user_items = (
        query.order_by(User.created_at.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )

    return UserListResponse(
        items=[_format_user_response(u) for u in user_items],
        total=total_count,
        page=page,
        limit=limit,
        total_pages=math.ceil(total_count / limit) if total_count > 0 else 1,
    )


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserCreate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Register a new employee/user record in the system.

    Args:
        payload (UserCreate): Input data for user registration.
        current_user (User): Admin executing the creation.
        db (Session): Database session.

    Returns:
        UserOut: Formatted response of the created user.

    Raises:
        HTTPException: If input validation fails or duplicates exist.
    """
    # 1. Validation: Full name length check
    cleaned_name = payload.full_name.strip()
    if len(cleaned_name) < MIN_FULL_NAME_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Họ và tên người dùng phải có ít nhất 2 ký tự.",
        )

    # 2. Validation: Enterprise email format and uniqueness check
    cleaned_email = _validate_and_normalize_email(payload.email, db)

    # 3. Validation: Auto-generate or check Employee ID
    if payload.employee_id and payload.employee_id.strip():
        final_emp_id = payload.employee_id.strip().upper()
        if db.query(User).filter(User.employee_id == final_emp_id).first():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Mã nhân viên '{final_emp_id}' đã tồn tại.",
            )
    else:
        max_num = 1000
        existing_emp_ids = db.query(User.employee_id).filter(User.employee_id.like("EMP-%")).all()
        for (eid,) in existing_emp_ids:
            match = re.match(r"^EMP-(\d+)$", eid)
            if match:
                val = int(match.group(1))
                if val > max_num:
                    max_num = val
        final_emp_id = f"EMP-{max_num + 1:04d}"

    # 4. Hash password if supplied (offload CPU-bound bcrypt from event loop)
    hashed_pw = await asyncio.to_thread(get_password_hash, payload.password) if payload.password else None

    # 5. Persist User entity
    new_user = User(
        employee_id=final_emp_id,
        full_name=cleaned_name,
        email=cleaned_email,
        phone=payload.phone.strip() if payload.phone else None,
        department=payload.department.strip() if payload.department else None,
        position=payload.position.strip() if payload.position else None,
        role=payload.role or "STAFF",
        status=payload.status or "WAITING",
        card_number=payload.card_number.strip() if payload.card_number else None,
        avatar_url=payload.avatar_url,
        hashed_password=hashed_pw,
    )

    role_record = db.query(Role).filter(Role.code == (payload.role or "STAFF")).first()
    if role_record:
        new_user.roles.append(role_record)

    db.add(new_user)
    db.flush()

    # 6. Synchronize assigned access areas
    if payload.access_areas:
        _sync_user_access_areas(new_user, payload.access_areas, db, replace_existing=False)

    # 7. Audit log & Commit
    audit = AuditLog(
        action="USER_CREATE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="user",
        entity_id=new_user.id,
        details={
            "employee_id": new_user.employee_id,
            "name": new_user.full_name,
            "status": new_user.status,
            "has_avatar": bool(new_user.avatar_url),
            "access_areas": payload.access_areas or [],
        },
    )
    db.add(audit)
    db.commit()
    db.refresh(new_user)

    # 8. Broadcast WebSocket Event
    try:
        await ws_manager.broadcast({
            "type": "USER_CREATED",
            "data": {
                "id": new_user.id,
                "employee_id": new_user.employee_id,
                "full_name": new_user.full_name,
                "status": new_user.status,
            }
        })
    except Exception:
        pass

    return _format_user_response(new_user)


@router.get("/next-employee-id")
def get_next_employee_id(
    current_user: User = Depends(require_permission("users:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Generate the next recommended employee ID in standardized EMP-xxxx format.

    Args:
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Generated next employee ID and format hint.
    """
    max_num = 1000
    existing_emp_ids = db.query(User.employee_id).filter(User.employee_id.like("EMP-%")).all()
    for (eid,) in existing_emp_ids:
        match = re.match(r"^EMP-(\d+)$", eid)
        if match:
            num = int(match.group(1))
            if num > max_num:
                max_num = num

    next_id = f"EMP-{max_num + 1:04d}"
    return {"employee_id": next_id, "locked": True, "format": "EMP-xxxx"}


@router.get("/{user_id}", response_model=UserOut)
def get_user_detail(
    user_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve single user details by ID or Employee Code.

    Args:
        user_id (str): User UUID or Employee ID.
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        UserOut: Detailed user record.

    Raises:
        HTTPException: If user not found.
    """
    user = db.query(User).filter(
        (User.id == user_id) | (User.employee_id == user_id),
        User.is_deleted == False,
    ).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy người dùng",
        )

    if (
        not user_has_permission(current_user, "users:view")
        and current_user.id != user.id
        and current_user.employee_id != user.employee_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền xem thông tin người dùng khác.",
        )

    return _format_user_response(user)


@router.put("/{user_id}", response_model=UserOut)
async def update_user(
    user_id: str,
    payload: UserUpdate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Update user profile attributes, assigned roles, and door access permissions.

    Args:
        user_id (str): User ID or employee ID to update.
        payload (UserUpdate): Update payload fields.
        current_user (User): Admin performing update.
        db (Session): Database session.

    Returns:
        UserOut: Updated user profile.
    """
    user = db.query(User).filter(
        (User.id == user_id) | (User.employee_id == user_id),
        User.is_deleted == False,
    ).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy người dùng",
        )

    if "full_name" in payload.model_fields_set and payload.full_name is not None:
        cleaned_name = payload.full_name.strip()
        if len(cleaned_name) < MIN_FULL_NAME_LENGTH:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Họ và tên người dùng phải có ít nhất 2 ký tự.",
            )
        user.full_name = cleaned_name

    if "email" in payload.model_fields_set:
        user.email = _validate_and_normalize_email(payload.email, db, exclude_user_id=user.id)

    if "phone" in payload.model_fields_set:
        user.phone = payload.phone.strip() if payload.phone and payload.phone.strip() else None

    if "department" in payload.model_fields_set:
        user.department = payload.department.strip() if payload.department and payload.department.strip() else None

    if "position" in payload.model_fields_set:
        user.position = payload.position.strip() if payload.position and payload.position.strip() else None

    if "role" in payload.model_fields_set and payload.role is not None:
        user.role = payload.role
        role_record = db.query(Role).filter(Role.code == payload.role).first()
        if role_record:
            user.roles = [role_record]

    status_revoked = False
    if "status" in payload.model_fields_set and payload.status is not None:
        normalized_status = payload.status.strip().upper()
        if normalized_status not in VALID_USER_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Trạng thái '{payload.status}' không hợp lệ.",
            )
        user.status = normalized_status
        if normalized_status != "ACTIVE":
            status_revoked = True

    if "card_number" in payload.model_fields_set:
        user.card_number = payload.card_number.strip() if payload.card_number and payload.card_number.strip() else None

    if "avatar_url" in payload.model_fields_set:
        cleaned_avatar = payload.avatar_url.strip() if payload.avatar_url and payload.avatar_url.strip() else None
        user.avatar_url = cleaned_avatar
        if user.face_profile:
            user.face_profile.master_photo_url = cleaned_avatar

    if payload.password:
        user.hashed_password = await asyncio.to_thread(get_password_hash, payload.password)

    if payload.access_areas is not None:
        _sync_user_access_areas(user, payload.access_areas, db, replace_existing=True)

    user.updated_at = datetime.now(timezone.utc)

    audit = AuditLog(
        action="USER_UPDATE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="user",
        entity_id=user.id,
        details={"updated_fields": list(payload.model_dump(exclude_unset=True).keys())},
    )
    db.add(audit)

    try:
        db.commit()
        db.refresh(user)
        if status_revoked:
            revoke_user_sessions(user.id)
    except Exception as exc:
        db.rollback()
        err_msg = (
            f"Lỗi khi lưu thông tin người dùng vào CSDL: {str(exc)}"
            if settings.DEBUG
            else "Lỗi khi lưu thông tin người dùng vào CSDL."
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=err_msg,
        )

    try:
        await ws_manager.broadcast({
            "type": "USER_UPDATED",
            "data": {
                "id": user.id,
                "employee_id": user.employee_id,
                "full_name": user.full_name,
                "status": user.status,
            }
        })
    except Exception:
        pass

    return _format_user_response(user)


@router.put("/{user_id}/status", response_model=UserOut)
def update_user_status(
    user_id: str,
    payload: UserStatusUpdate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Toggle or update the active status of a user account.

    Args:
        user_id (str): Target user identifier.
        payload (UserStatusUpdate): New status value.
        current_user (User): Admin performing update.
        db (Session): Database session.

    Returns:
        UserOut: Updated user profile.
    """
    user = db.query(User).filter(
        (User.id == user_id) | (User.employee_id == user_id),
        User.is_deleted == False,
    ).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy người dùng",
        )

    old_status = user.status
    normalized_status = (payload.status or "").strip().upper()
    if normalized_status not in VALID_USER_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Trạng thái '{payload.status}' không hợp lệ.",
        )
    user.status = normalized_status

    audit = AuditLog(
        action="USER_STATUS_CHANGE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="user",
        entity_id=user.id,
        details={"old_status": old_status, "new_status": normalized_status},
    )
    db.add(audit)
    db.commit()
    db.refresh(user)
    if normalized_status != "ACTIVE":
        revoke_user_sessions(user.id)

    return _format_user_response(user)


@router.delete("/{user_id}")
async def delete_user(
    user_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Soft-delete a user and safely clean up biometric and permission associations.

    Args:
        user_id (str): User identifier to delete.
        current_user (User): Admin performing deletion.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Confirmation message and deleted entity metadata.
    """
    user = db.query(User).filter(
        (User.id == user_id) | (User.employee_id == user_id),
        User.is_deleted == False,
    ).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy người dùng",
        )

    if user.is_superuser or user.employee_id == ROOT_ADMIN_EMPLOYEE_ID:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Không thể xóa tài khoản Quản trị viên tối cao ({ROOT_ADMIN_EMPLOYEE_ID}) của hệ thống",
        )

    user_full_name = user.full_name
    employee_code = user.employee_id
    user_uuid = user.id

    # 1. Clean up biometric FaceProfile
    db.query(FaceProfile).filter(
        (FaceProfile.user_id == user_uuid) | (FaceProfile.employee_id == employee_code)
    ).delete(synchronize_session=False)

    # 2. Clean up AccessRules
    db.query(AccessRule).filter(
        AccessRule.user_id == user_uuid
    ).delete(synchronize_session=False)

    # 3. Disconnect user_id on AccessLogs to maintain history
    db.query(AccessLog).filter(
        (AccessLog.user_id == user_uuid) | (AccessLog.employee_id == employee_code)
    ).update({"user_id": None}, synchronize_session=False)

    # 4. Record Audit Log
    audit = AuditLog(
        action="USER_DELETE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="user",
        entity_id=user_uuid,
        details={
            "employee_id": employee_code,
            "name": user_full_name,
            "deleted_by": current_user.full_name,
            "deleted_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    db.add(audit)

    # 5. Soft Delete User
    user.is_deleted = True
    user.status = "DELETED"
    if user.email:
        user.email = f"deleted_{uuid.uuid4().hex[:8]}_{user.email}"
    user.employee_id = f"DEL_{uuid.uuid4().hex[:8]}_{employee_code}"
    db.commit()
    revoke_user_sessions(user_uuid)

    # 6. Broadcast Real-time WebSocket Event
    try:
        await ws_manager.broadcast({
            "type": "USER_DELETED",
            "data": {
                "user_id": user_uuid,
                "employee_id": employee_code,
                "full_name": user_full_name,
            }
        })
    except Exception:
        pass

    return {
        "success": True,
        "message": f"Đã xóa người dùng '{user_full_name}' ({employee_code}) cùng dữ liệu khuôn mặt và phân quyền liên quan.",
        "user_id": user_uuid,
        "employee_id": employee_code,
    }


@router.get("/{user_id}/access-history")
def get_user_access_history(
    user_id: str,
    limit: int = Query(10, ge=1, le=50, description="Max history logs to return"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve access history for a specific user from database logs.

    Args:
        user_id (str): User identifier.
        limit (int): Maximum history items.
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        List[Dict[str, Any]]: List of historical access entries.
    """
    user = db.query(User).filter(
        (User.id == user_id) | (User.employee_id == user_id),
        User.is_deleted == False,
    ).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy người dùng",
        )

    if (
        not user_has_permission(current_user, "users:view")
        and current_user.id != user.id
        and current_user.employee_id != user.employee_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền xem lịch sử ra vào của người dùng khác.",
        )

    logs = (
        db.query(AccessLog)
        .filter((AccessLog.user_id == user.id) | (AccessLog.employee_id == user.employee_id))
        .order_by(AccessLog.timestamp.desc())
        .limit(limit)
        .all()
    )

    result = []
    for log in logs:
        ts = log.timestamp or datetime.now(timezone.utc)
        result.append({
            "location": log.door_name or "Cửa chính",
            "time": ts.strftime("%H:%M:%S"),
            "day": ts.strftime("%d/%m"),
            "type": "in" if log.result == "GRANTED" else "denied",
            "confidence": log.confidence,
        })
    return result
