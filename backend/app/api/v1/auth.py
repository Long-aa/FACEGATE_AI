"""
Authentication endpoints for FaceGate AI.

Handles credential verification, secure JWT issuance via HttpOnly cookies,
logout audit tracking, and current user profile resolution.
"""
from datetime import datetime, timezone
from typing import Any, List
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import (
    create_access_token,
    get_current_user,
    get_permissions_for_role,
    normalize_role,
    verify_password,
)
from app.database.session import get_db
from app.models.audit import AuditLog
from app.models.user import User
from app.schemas.common import LoginRequest, TokenResponse, UserProfileResponse

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
AUTH_COOKIE_NAME = "access_token"
SECONDS_IN_ONE_DAY = 86400
ADMIN_WILDCARD_PERMISSION = ["*"]

router = APIRouter()


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------
def _resolve_user_permissions(user: User) -> List[str]:
    """Resolve effective permission keys based on user role, M2M roles, and admin status.

    Args:
        user (User): Target user entity.

    Returns:
        List[str]: Combined, deduplicated list of permitted action strings.
    """
    if user.is_superuser or normalize_role(user.role) == "ADMIN":
        return ADMIN_WILDCARD_PERMISSION

    permissions = set(get_permissions_for_role(user.role))
    for role in user.roles:
        if role.permissions and isinstance(role.permissions, list):
            permissions.update(role.permissions)

    return sorted(permissions)


def _has_active_face_registration(user: User) -> bool:
    """Check whether the user possesses an active biometric face profile.

    Args:
        user (User): Target user model.

    Returns:
        bool: True if profile exists and status is ACTIVE.
    """
    return bool(user.face_profile and user.face_profile.status == "ACTIVE")


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
@router.post("/login", response_model=TokenResponse)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> Any:
    """Authenticate credentials, issue JWT access token, and set HttpOnly session cookie.

    Args:
        payload (LoginRequest): Username/email and password payload.
        response (Response): FastAPI response to set HTTP cookie.
        db (Session): Database session.

    Returns:
        TokenResponse: Signed token, profile metadata, and expiry timestamp.

    Raises:
        HTTPException: 401 for invalid credentials, 403 if account is locked.
    """
    # Step 1: Query user by email, employee_id, or full_name
    query_identity = payload.username_or_email.strip()
    user = (
        db.query(User)
        .filter(
            User.is_deleted == False,
            (User.email.ilike(query_identity))
            | (User.employee_id.ilike(query_identity))
            | (User.full_name.ilike(query_identity)),
        )
        .first()
    )

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản hoặc mật khẩu không chính xác",
        )

    # Step 2: Verify password hash
    if not user.hashed_password:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản chưa được thiết lập mật khẩu. Vui lòng liên hệ Quản trị viên.",
        )

    if not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản hoặc mật khẩu không chính xác",
        )

    # Step 3: Check account lockout status & allowed login roles
    if user.status == "LOCKED":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản của bạn đã bị khóa. Vui lòng liên hệ Quản trị viên.",
        )

    canonical_role = normalize_role(user.role)
    if canonical_role == "DEVICE":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản thiết bị phần cứng không được phép đăng nhập cổng quản trị web.",
        )

    # Step 4: Resolve permissions and generate JWT
    permissions = _resolve_user_permissions(user)
    token = create_access_token(
        subject=user.id,
        extra_claims={
            "employee_id": user.employee_id,
            "role": user.role,
            "is_superuser": user.is_superuser,
        },
    )

    # Step 5: Set secure HttpOnly session cookie
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        httponly=True,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        expires=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        samesite="lax",
        secure=not settings.DEBUG,
        path="/",
    )

    # Step 6: Record login audit event
    audit_entry = AuditLog(
        action="AUTH_LOGIN",
        user_id=user.id,
        user_name=user.full_name,
        entity_type="user",
        entity_id=user.id,
        details={"email": user.email, "role": user.role},
    )
    db.add(audit_entry)
    db.commit()

    has_face = _has_active_face_registration(user)

    return TokenResponse(
        access_token=token,
        token_type="bearer",
        user={
            "id": user.id,
            "employee_id": user.employee_id,
            "name": user.full_name,
            "email": user.email,
            "department": user.department,
            "role": user.role,
            "status": user.status,
            "is_superuser": user.is_superuser,
            "has_face_registration": has_face,
            "permissions": permissions,
        },
        expires_at=int(datetime.now(timezone.utc).timestamp()) + SECONDS_IN_ONE_DAY,
    )


@router.post("/logout")
def logout(
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Clear session authentication cookie and record user logout in audit trail.

    Args:
        response (Response): FastAPI response to delete cookie.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        dict: Success message.
    """
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")

    audit_entry = AuditLog(
        action="AUTH_LOGOUT",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="user",
        entity_id=current_user.id,
    )
    db.add(audit_entry)
    db.commit()

    return {"success": True, "message": "Đăng xuất thành công"}


@router.get("/me", response_model=UserProfileResponse)
def get_current_user_profile(
    current_user: User = Depends(get_current_user),
) -> Any:
    """Retrieve full account profile and effective permissions of currently authenticated user.

    Args:
        current_user (User): Authenticated user session.

    Returns:
        UserProfileResponse: Serialized user profile schema.
    """
    permissions = _resolve_user_permissions(current_user)
    has_face = _has_active_face_registration(current_user)

    return UserProfileResponse(
        id=current_user.id,
        employee_id=current_user.employee_id,
        full_name=current_user.full_name,
        email=current_user.email,
        phone=current_user.phone,
        department=current_user.department,
        position=current_user.position,
        role=current_user.role,
        status=current_user.status,
        is_superuser=current_user.is_superuser,
        avatar_url=current_user.avatar_url,
        has_face_registration=has_face,
        permissions=permissions,
    )
