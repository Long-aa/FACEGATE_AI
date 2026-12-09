"""
Role and permission management endpoints for FaceGate AI.

Provides role queries, permission matrix retrieval, and administrative
role permission assignments with structured audit logging.
"""
from typing import Any, Dict, List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import get_current_active_admin, get_current_user, require_permission
from app.database.session import get_db
from app.models.audit import AuditLog
from app.models.user import Role, User, user_roles
from app.schemas.common import RoleOut, RoleUpdatePermissions

router = APIRouter()

# ---------------------------------------------------------------------------
# Constants & Permission Registry
# ---------------------------------------------------------------------------
AVAILABLE_PERMISSIONS: List[Dict[str, str]] = [
    {"category": "Dashboard", "key": "dashboard:view", "name": "Xem Dashboard & Thống kê"},
    {"category": "Users", "key": "users:view", "name": "Xem danh sách người dùng"},
    {"category": "Users", "key": "users:create", "name": "Tạo mới người dùng"},
    {"category": "Users", "key": "users:edit", "name": "Chỉnh sửa người dùng"},
    {"category": "Users", "key": "users:delete", "name": "Xóa người dùng"},
    {"category": "Face", "key": "face:enroll", "name": "Đăng ký & nạp khuôn mặt"},
    {"category": "Doors", "key": "doors:view", "name": "Xem trạng thái cửa"},
    {"category": "Doors", "key": "doors:control", "name": "Điều khiển Khóa / Mở cửa từ xa"},
    {"category": "Doors", "key": "doors:emergency", "name": "Kích hoạt Chế độ Khẩn cấp (Sơ tán / Phong tỏa)"},
    {"category": "Cameras", "key": "cameras:view", "name": "Xem luồng camera trực tiếp"},
    {"category": "Cameras", "key": "cameras:manage", "name": "Cấu hình camera & RTSP"},
    {"category": "Access Rules", "key": "access_rules:manage", "name": "Quản lý quy tắc phân quyền theo giờ"},
    {"category": "Reports", "key": "reports:view", "name": "Xem báo cáo chấm công & lưu lượng"},
    {"category": "Reports", "key": "reports:export", "name": "Xuất báo cáo Excel / CSV"},
    {"category": "Settings", "key": "settings:view", "name": "Xem cấu hình hệ thống"},
    {"category": "Settings", "key": "settings:edit", "name": "Chỉnh sửa cấu hình & Tham số AI"},
    {"category": "Audit", "key": "audit:view", "name": "Xem nhật ký kiểm toán (Audit Logs)"},
]


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------
def _calculate_role_user_count(role: Role, db: Session) -> int:
    """Calculate the number of active users assigned to a specific role.

    Args:
        role (Role): Target role entity.
        db (Session): Database session.

    Returns:
        int: Number of assigned users.
    """
    count = db.query(user_roles).filter(user_roles.c.role_id == role.id).count()
    if count == 0:
        count = db.query(User).filter(User.role == role.code, User.is_deleted == False).count()
    return count


def _format_role_response(role: Role, user_count: int) -> RoleOut:
    """Format Role model and user count into RoleOut schema.

    Args:
        role (Role): Target role model.
        user_count (int): Computed assigned users count.

    Returns:
        RoleOut: Serialized role output model.
    """
    return RoleOut(
        id=role.id,
        code=role.code,
        name=role.name,
        description=role.description,
        permissions=role.permissions if isinstance(role.permissions, list) else [],
        user_count=user_count,
        created_at=role.created_at,
    )


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
@router.get("/permissions/available", response_model=List[dict])
def get_available_permissions(
    current_user: User = Depends(require_permission("roles:manage")),
) -> Any:
    """Retrieve full catalog of system permissions available for role assignment.

    Args:
        current_user (User): Authenticated user session.

    Returns:
        List[dict]: Complete list of permission dictionary items.
    """
    return AVAILABLE_PERMISSIONS


@router.get("", response_model=List[RoleOut])
def list_roles(
    current_user: User = Depends(require_permission("roles:manage")),
    db: Session = Depends(get_db),
) -> Any:
    """List all system roles with their assigned permission lists and member counts.

    Args:
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        List[RoleOut]: Collection of registered roles.
    """
    roles = db.query(Role).all()
    results = []
    for r in roles:
        user_count = _calculate_role_user_count(r, db)
        results.append(_format_role_response(r, user_count))

    return results


@router.get("/{code}", response_model=RoleOut)
def get_role_detail(
    code: str,
    current_user: User = Depends(require_permission("roles:manage")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve detailed role configuration by unique role code.

    Args:
        code (str): Role identifier code (ADMIN, OPERATOR, STAFF, SECURITY).
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        RoleOut: Role details and assigned user count.

    Raises:
        HTTPException: 404 status code if role does not exist.
    """
    role = db.query(Role).filter(Role.code == code.upper()).first()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy vai trò",
        )

    user_count = _calculate_role_user_count(role, db)
    return _format_role_response(role, user_count)


@router.put("/{code}/permissions", response_model=RoleOut)
def update_role_permissions(
    code: str,
    payload: RoleUpdatePermissions,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Update granted permission keys for a system role. Requires ADMIN privileges.

    Args:
        code (str): Target role code.
        payload (RoleUpdatePermissions): New permission keys list.
        current_user (User): Administrator user.
        db (Session): Database session.

    Returns:
        RoleOut: Updated role profile.

    Raises:
        HTTPException: 404 status code if role not found.
    """
    # Step 1: Find role
    role = db.query(Role).filter(Role.code == code.upper()).first()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy vai trò",
        )

    # Step 2: Apply new permissions
    role.permissions = payload.permissions

    # Step 3: Write audit entry
    audit_entry = AuditLog(
        action="ROLE_PERMISSIONS_UPDATE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="role",
        entity_id=role.id,
        details={"code": role.code, "permissions_count": len(payload.permissions)},
    )
    db.add(audit_entry)
    db.commit()
    db.refresh(role)

    # Step 4: Format and return
    user_count = _calculate_role_user_count(role, db)
    return _format_role_response(role, user_count)
