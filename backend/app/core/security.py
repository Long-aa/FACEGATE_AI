"""
Security and authentication utilities for FaceGate AI.
Handles password hashing with bcrypt, JWT token generation/validation/revocation,
constant-time internal service key checks, and RBAC permission dependencies.
"""
from datetime import datetime, timedelta, timezone
import hmac
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional
import uuid

import bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
import redis
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.session import get_db
from app.models.user import User

logger = logging.getLogger(__name__)
security_bearer = HTTPBearer(auto_error=False)
ALGORITHM = "HS256"

# ---------------------------------------------------------------------------
# Distributed Redis + In-Memory Fallback Token Revocation Store
# ---------------------------------------------------------------------------
_REVOKED_LOCK = threading.Lock()
_REVOKED_JTIS: Dict[str, float] = {}          # jti -> expires_at_ts
_USER_REVOKED_AFTER: Dict[str, float] = {}   # user_id -> unix_ts
_REDIS_AUTH_CLIENT: Optional[redis.Redis] = None
_REDIS_AUTH_RETRY_AFTER: float = 0.0
_REDIS_JTI_PREFIX = "facegate:auth:revoked_jti:"
_REDIS_USER_PREFIX = "facegate:auth:revoked_user:"

_PERMISSION_ALIASES: Dict[str, str] = {
    "face:enroll": "faces:enroll",
    "faces:enroll": "face:enroll",
}


def _get_auth_redis() -> Optional[redis.Redis]:
    global _REDIS_AUTH_CLIENT, _REDIS_AUTH_RETRY_AFTER
    now = time.monotonic()
    if now < _REDIS_AUTH_RETRY_AFTER:
        return None
    if _REDIS_AUTH_CLIENT is None:
        try:
            client = redis.Redis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=0.3,
                socket_timeout=0.3,
            )
            client.ping()
            _REDIS_AUTH_CLIENT = client
        except Exception as exc:
            logger.debug(f"Auth Redis unavailable ({exc}); using in-memory revocation store.")
            _REDIS_AUTH_CLIENT = None
            _REDIS_AUTH_RETRY_AFTER = now + 15.0
            return None
    return _REDIS_AUTH_CLIENT


def _reset_auth_redis() -> None:
    global _REDIS_AUTH_CLIENT, _REDIS_AUTH_RETRY_AFTER
    _REDIS_AUTH_CLIENT = None
    _REDIS_AUTH_RETRY_AFTER = time.monotonic() + 15.0


def clear_revocation_state() -> None:
    """Clear local and Redis revocation state (used by unit tests)."""
    with _REVOKED_LOCK:
        _REVOKED_JTIS.clear()
        _USER_REVOKED_AFTER.clear()
    client = _get_auth_redis()
    if client is not None:
        try:
            for pattern in (f"{_REDIS_JTI_PREFIX}*", f"{_REDIS_USER_PREFIX}*"):
                keys = list(client.scan_iter(match=pattern, count=200))
                if keys:
                    client.delete(*keys)
        except Exception:
            _reset_auth_redis()


def _prune_revoked_locked(now_ts: float) -> None:
    if len(_REVOKED_JTIS) > 1000:
        expired = [k for k, exp in _REVOKED_JTIS.items() if exp <= now_ts]
        for k in expired:
            _REVOKED_JTIS.pop(k, None)
    if len(_USER_REVOKED_AFTER) > 2000:
        cutoff = now_ts - settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
        old_users = [uid for uid, ts in _USER_REVOKED_AFTER.items() if ts < cutoff]
        for uid in old_users:
            _USER_REVOKED_AFTER.pop(uid, None)


def revoke_token(jti: Optional[str], exp: Optional[int] = None) -> None:
    """Revoke a specific JWT ID across all workers until its expiry timestamp."""
    if not jti:
        return
    now_ts = time.time()
    exp_ts = float(exp) if exp else (now_ts + settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60)
    ttl_seconds = max(60, int(exp_ts - now_ts))
    with _REVOKED_LOCK:
        _prune_revoked_locked(now_ts)
        _REVOKED_JTIS[jti] = exp_ts
    client = _get_auth_redis()
    if client is not None:
        try:
            client.setex(f"{_REDIS_JTI_PREFIX}{jti}", ttl_seconds, "1")
        except Exception:
            _reset_auth_redis()


def revoke_user_sessions(user_id: str) -> None:
    """Invalidate all previously issued JWTs for a user across all workers."""
    if not user_id:
        return
    now_ts = time.time()
    ttl_seconds = max(60, int(settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60))
    with _REVOKED_LOCK:
        _prune_revoked_locked(now_ts)
        _USER_REVOKED_AFTER[user_id] = now_ts
    client = _get_auth_redis()
    if client is not None:
        try:
            client.setex(f"{_REDIS_USER_PREFIX}{user_id}", ttl_seconds, str(now_ts))
        except Exception:
            _reset_auth_redis()


def is_token_revoked(payload: Dict[str, Any]) -> bool:
    """Check whether a decoded JWT has been revoked individually or by user-level invalidation."""
    jti = payload.get("jti")
    sub = payload.get("sub")
    iat = payload.get("iat")
    now_ts = time.time()
    with _REVOKED_LOCK:
        if jti and jti in _REVOKED_JTIS:
            if _REVOKED_JTIS[jti] > now_ts:
                return True
            _REVOKED_JTIS.pop(jti, None)
        if sub and sub in _USER_REVOKED_AFTER:
            revoked_at = _USER_REVOKED_AFTER[sub]
            if iat is None or float(iat) <= revoked_at:
                return True

    client = _get_auth_redis()
    if client is not None:
        try:
            keys_to_check: List[str] = []
            if jti:
                keys_to_check.append(f"{_REDIS_JTI_PREFIX}{jti}")
            if sub:
                keys_to_check.append(f"{_REDIS_USER_PREFIX}{sub}")
            if keys_to_check:
                vals = client.mget(keys_to_check)
                idx = 0
                if jti:
                    if vals[idx] is not None:
                        return True
                    idx += 1
                if sub and vals[idx] is not None:
                    try:
                        revoked_at = float(vals[idx])
                    except (TypeError, ValueError):
                        revoked_at = now_ts
                    if iat is None or float(iat) <= revoked_at:
                        return True
        except Exception:
            _reset_auth_redis()
    return False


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
    """Hash a password using bcrypt (rejects > 72 UTF-8 bytes or empty inputs cleanly)."""
    password_bytes = password.encode("utf-8")
    if len(password_bytes) > 72:
        raise ValueError("Mật khẩu không được vượt quá 72 byte")
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password_bytes, salt).decode("utf-8")


def create_access_token(
    subject: str,
    extra_claims: Optional[Dict[str, Any]] = None,
    expires_delta: Optional[timedelta] = None,
) -> str:
    """Generate a signed JWT access token with jti & iat claims."""
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode: Dict[str, Any] = {
        "sub": subject,
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": expire,
    }
    if extra_claims:
        to_encode.update(extra_claims)
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=ALGORITHM)


def decode_access_token(token: str) -> Optional[Dict[str, Any]]:
    """Decode and validate a JWT access token, returning None if invalid or revoked."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
        if is_token_revoked(payload):
            return None
        return payload
    except JWTError:
        return None


def extract_token_from_request(request: Request, auth: Optional[HTTPAuthorizationCredentials] = None) -> Optional[str]:
    """Extract JWT token from Authorization Bearer header or HttpOnly cookie."""
    if auth and auth.credentials:
        return auth.credentials
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header.split(" ", 1)[1].strip()
    cookie_token = request.cookies.get("access_token")
    if cookie_token:
        return cookie_token
    return None


def is_internal_service_key_valid(provided_key: Optional[str]) -> bool:
    """Constant-time validation of X-Internal-Service-Key header."""
    configured_key = getattr(settings, "INTERNAL_SERVICE_KEY", "")
    if not provided_key or not configured_key:
        return False
    return hmac.compare_digest(provided_key.encode("utf-8"), configured_key.encode("utf-8"))


def build_internal_service_principal() -> User:
    """Construct a dedicated synthetic principal for internal microservices."""
    return User(
        id="internal-service-id",
        employee_id="SYS-0001",
        full_name="FaceGate Internal Service",
        role="ADMIN",
        is_superuser=True,
        status="ACTIVE",
        is_deleted=False,
    )


def get_current_user_optional(
    request: Request,
    auth: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
    db: Session = Depends(get_db),
) -> Optional[User]:
    """Get the current active, non-deleted authenticated user if a valid token is provided, else None."""
    token = extract_token_from_request(request, auth)
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        return None
    user_id = payload["sub"]
    user = db.query(User).filter(User.id == user_id, User.is_deleted == False).first()
    if not user or user.status not in ("ACTIVE", "WAITING"):
        return None
    return user


def _is_waiting_self_service_allowed(request: Request, user: User) -> bool:
    """Restrict WAITING accounts strictly to self-onboarding and personal read endpoints."""
    path = request.url.path.rstrip("/")
    allowed_prefixes = (
        "/api/v1/auth/me",
        "/api/v1/auth/logout",
        "/api/v1/auth/change-password",
        "/api/v1/faces/pre-check",
        "/api/v1/faces/verify-camera",
        "/api/v1/faces/enroll",
        "/api/v1/access-logs/my",
        "/api/v1/notifications",
    )
    if any(path == p or path.startswith(p + "/") for p in allowed_prefixes):
        return True
    if request.method == "GET":
        if path in (f"/api/v1/users/{user.id}", f"/api/v1/users/{user.employee_id}"):
            return True
        if user.employee_id and path == f"/api/v1/faces/{user.employee_id}":
            return True
    return False


def get_current_user(
    request: Request,
    auth: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
    db: Session = Depends(get_db),
) -> User:
    """FastAPI dependency enforcing valid JWT/cookie for an ACTIVE or WAITING (onboarding) non-deleted User."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Thông tin xác thực không hợp lệ hoặc đã hết hạn",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token = extract_token_from_request(request, auth)
    if not token:
        raise credentials_exception

    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        raise credentials_exception

    user_id = payload["sub"]
    user = db.query(User).filter(User.id == user_id, User.is_deleted == False).first()
    if not user:
        raise credentials_exception

    if user.status == "LOCKED":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản đã bị khóa",
        )
    if user.status == "WAITING":
        if not _is_waiting_self_service_allowed(request, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tài khoản đang chờ hoàn tất đăng ký khuôn mặt (WAITING). Vui lòng hoàn tất bước đăng ký Face ID trước.",
            )
        return user
    if user.status != "ACTIVE":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản hiện không ở trạng thái hoạt động (ACTIVE)",
        )
    return user


def get_current_user_or_service(
    request: Request,
    auth: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
    db: Session = Depends(get_db),
) -> User:
    """Allow either a valid active user JWT/cookie or a valid Internal Service API Key."""
    internal_key = request.headers.get("X-Internal-Service-Key") or request.headers.get("X-API-Key")
    if is_internal_service_key_valid(internal_key):
        return build_internal_service_principal()
    return get_current_user(request, auth, db)


def get_current_active_admin(
    current_user: User = Depends(get_current_user),
) -> User:
    """FastAPI dependency requiring Admin or Superuser privileges."""
    if not current_user.is_superuser and normalize_role(current_user.role) != "ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền truy cập chức năng này (Yêu cầu quyền Quản trị viên)",
        )
    return current_user


_ROLE_ALIASES: Dict[str, str] = {
    "EMPLOYEE": "USER",
    "STAFF": "USER",
    "NHÂN VIÊN": "USER",
    "NHAN VIEN": "USER",
    "OPERATOR": "SECURITY",
    "GUARD": "SECURITY",
}

_ROLE_PERMISSION_MAP: Dict[str, List[str]] = {
    "roles:manage": ["ADMIN"],
    "faces:view": ["ADMIN", "SECURITY"],
    "faces:enroll": ["ADMIN", "USER"],
    "faces:delete": ["ADMIN"],
    "recognition:verify": ["ADMIN", "USER", "DEVICE"],
    "doors:view": ["ADMIN", "SECURITY"],
    "doors:control": ["ADMIN", "SECURITY", "DEVICE"],
    "doors:manage": ["ADMIN"],
    "cameras:view": ["ADMIN", "SECURITY"],
    "cameras:manage": ["ADMIN"],
    "access_rules:manage": ["ADMIN"],
    "dashboard:view": ["ADMIN", "SECURITY"],
    "reports:view": ["ADMIN", "SECURITY"],
    "reports:export": ["ADMIN", "SECURITY"],
    "alerts:view": ["ADMIN", "SECURITY"],
    "alerts:resolve": ["ADMIN", "SECURITY"],
    "access_logs:view": ["ADMIN", "SECURITY"],
    "users:view": ["ADMIN", "SECURITY"],
    "users:manage": ["ADMIN"],
    "departments:view": ["ADMIN", "SECURITY"],
    "departments:manage": ["ADMIN"],
    "settings:view": ["ADMIN", "SECURITY"],
    "settings:edit": ["ADMIN"],
    "audit:view": ["ADMIN"],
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


def user_has_permission(user: User, permission_key: str) -> bool:
    """Evaluate permission against superuser flag, static role matrix, and DB M2M roles."""
    if getattr(user, "is_superuser", False):
        return True
    user_role = normalize_role(user.role)
    if user_role == "ADMIN":
        return True

    allowed_roles = _ROLE_PERMISSION_MAP.get(permission_key, [])
    if user_role in allowed_roles:
        return True

    alias_key = _PERMISSION_ALIASES.get(permission_key)
    for role_obj in getattr(user, "roles", []) or []:
        perms = getattr(role_obj, "permissions", None)
        if isinstance(perms, list):
            if "*" in perms or permission_key in perms or (alias_key and alias_key in perms):
                return True
    return False


def require_permission(permission_key: str) -> Callable[..., User]:
    """FastAPI dependency factory enforcing permission on an endpoint."""
    allowed_roles = _ROLE_PERMISSION_MAP.get(permission_key, ["ADMIN"])

    def _check(current_user: User = Depends(get_current_user)) -> User:
        if not user_has_permission(current_user, permission_key):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Bạn không có quyền thực hiện thao tác '{permission_key}'. "
                    f"Yêu cầu một trong các vai trò: {', '.join(allowed_roles)}."
                ),
            )
        return current_user

    return _check
