"""
Authentication endpoints for FaceGate AI.
Handles credential verification with brute-force rate limiting, JWT issuance via
HttpOnly cookies, JTI revocation on logout, and current user profile resolution.
"""
from datetime import datetime, timezone
import logging
import threading
import time
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
import redis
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
LOGIN_IP_MAX_ATTEMPTS = 30
LOGIN_WINDOW_SECONDS = 300.0
_LOGIN_ATTEMPTS: Dict[str, List[float]] = {}
_LOGIN_LOCK = threading.Lock()
_REDIS_LOGIN_CLIENT: Optional[redis.Redis] = None
_REDIS_LOGIN_RETRY_AFTER: float = 0.0
_REDIS_LOGIN_PREFIX = "facegate:auth:login_fail:"
logger = logging.getLogger(__name__)

router = APIRouter()


def _get_login_redis() -> Optional[redis.Redis]:
    global _REDIS_LOGIN_CLIENT, _REDIS_LOGIN_RETRY_AFTER
    now = time.monotonic()
    if now < _REDIS_LOGIN_RETRY_AFTER:
        return None
    if _REDIS_LOGIN_CLIENT is None:
        try:
            client = redis.Redis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=0.3,
                socket_timeout=0.3,
            )
            client.ping()
            _REDIS_LOGIN_CLIENT = client
        except Exception:
            _REDIS_LOGIN_CLIENT = None
            _REDIS_LOGIN_RETRY_AFTER = now + 15.0
            return None
    return _REDIS_LOGIN_CLIENT


def _reset_login_redis() -> None:
    global _REDIS_LOGIN_CLIENT, _REDIS_LOGIN_RETRY_AFTER
    _REDIS_LOGIN_CLIENT = None
    _REDIS_LOGIN_RETRY_AFTER = time.monotonic() + 15.0


def clear_login_rate_limits() -> None:
    """Clear local and Redis login rate-limit state (primarily for tests)."""
    with _LOGIN_LOCK:
        _LOGIN_ATTEMPTS.clear()
    client = _get_login_redis()
    if client is not None:
        try:
            keys = list(client.scan_iter(match=f"{_REDIS_LOGIN_PREFIX}*", count=200))
            if keys:
                client.delete(*keys)
        except Exception:
            _reset_login_redis()


def _rate_keys(rate_key: str) -> tuple[str, str]:
    ip_part = rate_key.split(":", 1)[0] if ":" in rate_key else rate_key
    return rate_key, f"ip:{ip_part}"


def _check_login_rate_limit(key: str) -> None:
    acct_key, ip_key = _rate_keys(key)
    client = _get_login_redis()
    if client is not None:
        try:
            acct_raw, ip_raw = client.mget(
                f"{_REDIS_LOGIN_PREFIX}{acct_key}",
                f"{_REDIS_LOGIN_PREFIX}{ip_key}",
            )
            if (acct_raw and int(acct_raw) >= LOGIN_MAX_ATTEMPTS) or (ip_raw and int(ip_raw) >= LOGIN_IP_MAX_ATTEMPTS):
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Đăng nhập thất bại quá nhiều lần. Vui lòng thử lại sau 5 phút.",
                )
            return
        except HTTPException:
            raise
        except Exception:
            _reset_login_redis()

    now = time.monotonic()
    with _LOGIN_LOCK:
        if len(_LOGIN_ATTEMPTS) > 1000:
            stale = [k for k, ts_list in _LOGIN_ATTEMPTS.items() if not ts_list or (now - ts_list[-1]) > LOGIN_WINDOW_SECONDS]
            for k in stale:
                _LOGIN_ATTEMPTS.pop(k, None)
        recent_acct = [ts for ts in _LOGIN_ATTEMPTS.get(acct_key, []) if (now - ts) <= LOGIN_WINDOW_SECONDS]
        recent_ip = [ts for ts in _LOGIN_ATTEMPTS.get(ip_key, []) if (now - ts) <= LOGIN_WINDOW_SECONDS]
        _LOGIN_ATTEMPTS[acct_key] = recent_acct
        _LOGIN_ATTEMPTS[ip_key] = recent_ip
        if len(recent_acct) >= LOGIN_MAX_ATTEMPTS or len(recent_ip) >= LOGIN_IP_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Đăng nhập thất bại quá nhiều lần. Vui lòng thử lại sau 5 phút.",
            )


def _record_login_failure(key: str) -> None:
    acct_key, ip_key = _rate_keys(key)
    client = _get_login_redis()
    if client is not None:
        try:
            ttl = int(LOGIN_WINDOW_SECONDS)
            pipe = client.pipeline()
            for rkey in (f"{_REDIS_LOGIN_PREFIX}{acct_key}", f"{_REDIS_LOGIN_PREFIX}{ip_key}"):
                pipe.incr(rkey)
                pipe.expire(rkey, ttl)
            pipe.execute()
            return
        except Exception:
            _reset_login_redis()

    now = time.monotonic()
    with _LOGIN_LOCK:
        for rkey in (acct_key, ip_key):
            recent = [ts for ts in _LOGIN_ATTEMPTS.get(rkey, []) if (now - ts) <= LOGIN_WINDOW_SECONDS]
            recent.append(now)
            _LOGIN_ATTEMPTS[rkey] = recent


def _clear_login_failures(key: str) -> None:
    acct_key, _ = _rate_keys(key)
    client = _get_login_redis()
    if client is not None:
        try:
            client.delete(f"{_REDIS_LOGIN_PREFIX}{acct_key}")
        except Exception:
            _reset_login_redis()
    with _LOGIN_LOCK:
        _LOGIN_ATTEMPTS.pop(acct_key, None)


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
        secure=settings.cookie_secure_flag,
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
