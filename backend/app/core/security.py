"""
Security and authentication utilities for FaceGate AI.
Handles password hashing with bcrypt, JWT token generation/validation,
and FastAPI authentication dependencies.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.session import get_db
from app.models.user import User

import bcrypt

# HTTP Bearer authentication scheme
security_bearer = HTTPBearer(auto_error=False)

ALGORITHM = "HS256"


def verify_password(plain_password: str, hashed_password: Optional[str]) -> bool:
    """Verify a plain-text password against a bcrypt hash."""
    if not hashed_password or not plain_password:
        return False
    try:
        password_bytes = plain_password.encode("utf-8")[:72]
        hash_bytes = hashed_password.encode("utf-8")
        return bcrypt.checkpw(password_bytes, hash_bytes)
    except Exception:
        return False


def get_password_hash(password: str) -> str:
    """Hash a password using bcrypt."""
    password_bytes = password.encode("utf-8")[:72]
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password_bytes, salt).decode("utf-8")


def create_access_token(
    subject: str,
    extra_claims: Optional[Dict[str, Any]] = None,
    expires_delta: Optional[timedelta] = None,
) -> str:
    """Generate a signed JWT access token."""
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode: Dict[str, Any] = {"sub": subject, "exp": expire}
    if extra_claims:
        to_encode.update(extra_claims)

    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def decode_access_token(token: str) -> Optional[Dict[str, Any]]:
    """Decode and validate a JWT access token."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except JWTError:
        return None


def _extract_token(request: Request, auth: Optional[HTTPAuthorizationCredentials]) -> Optional[str]:
    """Extract token from Authorization Bearer header or access_token cookie."""
    if auth and auth.credentials:
        return auth.credentials
    cookie_token = request.cookies.get("access_token")
    if cookie_token:
        return cookie_token
    return None


def get_current_user_optional(
    request: Request,
    auth: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
    db: Session = Depends(get_db),
) -> Optional[User]:
    """Get the current authenticated user if a valid token is provided, else None."""
    token = _extract_token(request, auth)
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        return None
    user_id = payload["sub"]
    return db.query(User).filter(User.id == user_id).first()


def get_current_user(
    request: Request,
    auth: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
    db: Session = Depends(get_db),
) -> User:
    """FastAPI dependency that enforces a valid Bearer token or HttpOnly cookie and returns the User."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Thông tin xác thực không hợp lệ hoặc đã hết hạn",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token = _extract_token(request, auth)
    if not token:
        raise credentials_exception

    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        raise credentials_exception

    user_id = payload["sub"]
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise credentials_exception

    if user.status == "LOCKED":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản đã bị khóa",
        )
    return user


def get_current_user_or_service(
    request: Request,
    auth: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
    db: Session = Depends(get_db),
) -> User:
    """
    FastAPI dependency that allows either:
    1. Valid user Bearer JWT / HttpOnly cookie
    2. Internal Service API Key (X-Internal-Service-Key or X-API-Key)
    """
    internal_key = request.headers.get("X-Internal-Service-Key") or request.headers.get("X-API-Key")
    configured_key = getattr(settings, "INTERNAL_SERVICE_KEY", "facegate-internal-secret-key")
    if internal_key and internal_key == configured_key:
        service_user = db.query(User).filter(User.status == "ACTIVE").first()
        if not service_user:
            service_user = User(
                id="internal-service-id",
                employee_id="SYS-0001",
                full_name="AI Internal Service",
                role="ADMIN",
                status="ACTIVE",
            )
        return service_user

    return get_current_user(request, auth, db)


def get_current_active_admin(
    current_user: User = Depends(get_current_user),
) -> User:
    """FastAPI dependency that requires the user to be an Admin or Superuser."""
    if not current_user.is_superuser and current_user.role != "ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền truy cập chức năng này (Yêu cầu quyền Quản trị viên)",
        )
    return current_user


# ---------------------------------------------------------------------------
# Permission Matrix (theo Use Case diagram - 4 Actors)
# ---------------------------------------------------------------------------
# 4 Actors:
#   - ADMIN    : Quản trị viên (UC1, UC2, UC4 báo cáo, UC5 toàn quyền)
#   - SECURITY : Cán bộ an ninh (UC1 login, UC4 giám sát/cảnh báo/báo cáo, điều khiển cửa)
#   - USER     : Nhân viên (UC1 login, UC2 tự đăng ký khuôn mặt, UC3 nhận diện khuôn mặt)
#   - DEVICE   : Thiết bị phần cứng (UC3 thu nhận khung hình camera, kích hoạt mở rờ-le cửa)
_ROLE_ALIASES: Dict[str, str] = {
    "EMPLOYEE": "USER",
    "STAFF": "USER",
    "NHÂN VIÊN": "USER",
    "NHAN VIEN": "USER",
    "OPERATOR": "SECURITY",
    "GUARD": "SECURITY",
}

_ROLE_PERMISSION_MAP: Dict[str, List[str]] = {
    # UC1 - Xác thực & Phân quyền
    "roles:manage":           ["ADMIN"],
    # UC2 - Đăng ký sinh trắc học (Admin & Nhân viên tự đăng ký)
    "faces:enroll":           ["ADMIN", "USER"],
    "faces:delete":           ["ADMIN"],
    # UC3 - Nhận diện & kiểm soát cửa
    "recognition:verify":     ["ADMIN", "USER", "DEVICE"],
    "doors:control":          ["ADMIN", "SECURITY", "DEVICE"],
    "doors:manage":           ["ADMIN"],
    "cameras:manage":         ["ADMIN"],
    "access_rules:manage":    ["ADMIN"],
    # UC4 - Giám sát & báo cáo (Admin & Cán bộ an ninh)
    "dashboard:view":         ["ADMIN", "SECURITY"],
    "reports:view":           ["ADMIN", "SECURITY"],
    "reports:export":         ["ADMIN", "SECURITY"],
    "alerts:view":            ["ADMIN", "SECURITY"],
    "alerts:resolve":         ["ADMIN", "SECURITY"],
    "access_logs:view":       ["ADMIN", "SECURITY"],
    # UC5 - Quản trị hệ thống (chỉ Admin)
    "users:manage":           ["ADMIN"],
    "departments:manage":     ["ADMIN"],
    "settings:edit":          ["ADMIN"],
    "audit:view":             ["ADMIN"],
}


def normalize_role(role: Optional[str]) -> str:
    """Normalize role aliases (EMPLOYEE/STAFF -> USER, OPERATOR -> SECURITY)."""
    raw = (role or "USER").strip().upper()
    return _ROLE_ALIASES.get(raw, raw)


def get_permissions_for_role(role: Optional[str]) -> List[str]:
    """Return all permission keys granted to a role by _ROLE_PERMISSION_MAP."""
    normalized = normalize_role(role)
    if normalized == "ADMIN":
        return ["*"]
    return sorted(
        perm_key
        for perm_key, allowed_roles in _ROLE_PERMISSION_MAP.items()
        if normalized in allowed_roles
    )


def require_permission(permission_key: str) -> Callable[..., User]:
    """FastAPI dependency factory: enforce role-based permission on an endpoint.

    Usage::

        @router.delete("/{id}")
        def delete_item(
            id: str,
            current_user: User = Depends(require_permission("users:manage")),
        ):
            ...

    Args:
        permission_key (str): Permission key from _ROLE_PERMISSION_MAP.

    Returns:
        Callable: FastAPI ``Depends``-compatible dependency function.

    Raises:
        HTTPException: 403 if the user's role is not in the allowed list.
    """
    def _check(current_user: User = Depends(get_current_user)) -> User:
        allowed_roles = _ROLE_PERMISSION_MAP.get(permission_key, [])
        user_role = normalize_role(current_user.role)
        is_superuser = getattr(current_user, "is_superuser", False)
        if not is_superuser and user_role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Bạn không có quyền thực hiện thao tác '{permission_key}'. "
                    f"Yêu cầu một trong các vai trò: {', '.join(allowed_roles)}."
                ),
            )
        return current_user
    return _check
