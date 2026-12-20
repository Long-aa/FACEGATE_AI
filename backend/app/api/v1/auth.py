"""
Authentication endpoints for FaceGate AI.
Handles credential verification with brute-force rate limiting, JWT issuance via
HttpOnly cookies, JTI revocation on logout, and current user profile resolution.
"""
from datetime import datetime, timezone
import threading
import time
from typing import Any, Dict, List
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import (
    create_access_token,
    decode_access_token,
    extract_token_from_request,
    get_current_user,
    get_password_hash,
    get_permissions_for_role,
    normalize_role,
    revoke_token,
    verify_password,
)
from app.database.session import get_db
from app.models.audit import AuditLog
from app.models.user import User
from app.schemas.common import ChangePasswordRequest, LoginRequest, TokenResponse, UserProfileResponse

AUTH_COOKIE_NAME = "access_token"
SECONDS_IN_ONE_DAY = 86400
ADMIN_WILDCARD_PERMISSION = ["*"]

LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW_SECONDS = 300.0
_LOGIN_ATTEMPTS: Dict[str, List[float]] = {}
_LOGIN_LOCK = threading.Lock()

router = APIRouter()


def _check_login_rate_limit(key: str) -> None:
    now = time.monotonic()
    with _LOGIN_LOCK:
        if len(_LOGIN_ATTEMPTS) > 1000:
            stale = [k for k, ts_list in _LOGIN_ATTEMPTS.items() if not ts_list or (now - ts_list[-1]) > LOGIN_WINDOW_SECONDS]
            for k in stale:
                _LOGIN_ATTEMPTS.pop(k, None)
        recent = [ts for ts in _LOGIN_ATTEMPTS.get(key, []) if (now - ts) <= LOGIN_WINDOW_SECONDS]
        _LOGIN_ATTEMPTS[key] = recent
        if len(recent) >= LOGIN_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Đăng nhập thất bại quá nhiều lần. Vui lòng thử lại sau 5 phút.",
            )


def _record_login_failure(key: str) -> None:
    now = time.monotonic()
    with _LOGIN_LOCK:
        recent = [ts for ts in _LOGIN_ATTEMPTS.get(key, []) if (now - ts) <= LOGIN_WINDOW_SECONDS]
        recent.append(now)
        _LOGIN_ATTEMPTS[key] = recent


def _clear_login_failures(key: str) -> None:
    with _LOGIN_LOCK:
        _LOGIN_ATTEMPTS.pop(key, None)


def _resolve_user_permissions(user: User) -> List[str]:
    if user.is_superuser or normalize_role(user.role) == "ADMIN":
        return ADMIN_WILDCARD_PERMISSION

    permissions = set(get_permissions_for_role(user.role))
    for role in user.roles:
        if role.permissions and isinstance(role.permissions, list):
            permissions.update(role.permissions)
    return sorted(permissions)


def _has_active_face_registration(user: User) -> bool:
    return bool(user.face_profile and user.face_profile.status == "ACTIVE")


@router.post("/login", response_model=TokenResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> Any:
    """Authenticate credentials by unique email/employee_id and issue JWT cookie."""
    query_identity = payload.username_or_email.strip()
    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"{client_ip}:{query_identity.lower()}"
    _check_login_rate_limit(rate_key)

    user = (
        db.query(User)
        .filter(
            User.is_deleted == False,
            (User.email.ilike(query_identity)) | (User.employee_id.ilike(query_identity)),
        )
        .first()
    )

    if not user or not user.hashed_password or not verify_password(payload.password, user.hashed_password):
        _record_login_failure(rate_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản hoặc mật khẩu không chính xác",
        )

    if user.status == "LOCKED":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản của bạn đã bị khóa. Vui lòng liên hệ Quản trị viên.",
        )
    if user.status not in ("ACTIVE", "WAITING"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản chưa được kích hoạt hoặc đã ngừng hoạt động.",
        )

    canonical_role = normalize_role(user.role)
    if canonical_role == "DEVICE":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản thiết bị phần cứng không được phép đăng nhập cổng quản trị web.",
        )

    _clear_login_failures(rate_key)
    permissions = _resolve_user_permissions(user)
    token = create_access_token(
        subject=user.id,
        extra_claims={
            "employee_id": user.employee_id,
            "role": user.role,
            "is_superuser": user.is_superuser,
        },
    )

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

    audit_entry = AuditLog(
        action="AUTH_LOGIN",
        user_id=user.id,
        user_name=user.full_name,
        entity_type="user",
        entity_id=user.id,
        ip_address=client_ip,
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
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Clear session cookie, revoke current JWT ID, and record logout in audit trail."""
    token = extract_token_from_request(request)
    if token:
        decoded = decode_access_token(token)
        if decoded:
            revoke_token(decoded.get("jti"), decoded.get("exp"))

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
    """Retrieve full account profile and effective permissions of authenticated user."""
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


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Allow an authenticated user (ACTIVE or WAITING) to update their password."""
    if not current_user.hashed_password or not verify_password(payload.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mật khẩu hiện tại không chính xác",
        )
    if payload.new_password == payload.current_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mật khẩu mới phải khác mật khẩu hiện tại",
        )

    current_user.hashed_password = get_password_hash(payload.new_password)
    current_user.updated_at = datetime.now(timezone.utc)
    client_ip = request.client.host if request.client else "unknown"
    db.add(
        AuditLog(
            action="AUTH_CHANGE_PASSWORD",
            user_id=current_user.id,
            user_name=current_user.full_name,
            entity_type="user",
            entity_id=current_user.id,
            ip_address=client_ip,
            details={"employee_id": current_user.employee_id},
        )
    )
    db.commit()
    return {"success": True, "message": "Đổi mật khẩu thành công"}
