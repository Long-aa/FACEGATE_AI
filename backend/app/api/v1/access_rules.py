"""
Access rules management endpoints for FaceGate AI.
Allows defining time-based and department-based access control policies per door.
"""
from __future__ import annotations

import re
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user, require_permission
from app.database.session import get_db
from app.models.access_rule import AccessRule
from app.models.audit import AuditLog
from app.models.door import Door
from app.models.user import User
from app.schemas.common import (
    AccessRuleCreate,
    AccessRuleOut,
    AccessRuleUpdate,
)

router = APIRouter()

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_START_TIME: str = "00:00:00"
DEFAULT_END_TIME: str = "23:59:59"
ALL_DAYS_OF_WEEK: List[int] = [1, 2, 3, 4, 5, 6, 7]
TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$")


# ─────────────────────────────────────────────────────────────────────────────
# VALIDATION & SERIALIZATION HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _normalize_optional_str(value: Optional[str]) -> Optional[str]:
    """Strip whitespace and convert empty strings to None (prevents FK '' errors)."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _normalize_time_str(time_val: Optional[str], default: str) -> str:
    """Normalize HH:MM or HH:MM:SS string to HH:MM:SS and validate format.

    Args:
        time_val (Optional[str]): Input time string.
        default (str): Fallback time if input is None or empty.

    Returns:
        str: Validated 8-character HH:MM:SS time string.

    Raises:
        HTTPException: 400 if the time format is invalid.
    """
    cleaned = _normalize_optional_str(time_val)
    if cleaned is None:
        return default
    match = TIME_PATTERN.match(cleaned)
    if not match:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Định dạng thời gian không hợp lệ '{cleaned}' (yêu cầu HH:MM hoặc HH:MM:SS)",
        )
    hour, minute, second = match.group(1), match.group(2), match.group(3) or "00"
    return f"{hour}:{minute}:{second}"


def _validate_time_window(start_time: str, end_time: str) -> None:
    """Ensure start_time is not after end_time."""
    if start_time > end_time:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Giờ bắt đầu ({start_time}) không được lớn hơn giờ kết thúc ({end_time})",
        )


def _validate_allowed_days(days: Optional[List[int]]) -> List[int]:
    """Validate and deduplicate ISO weekday numbers (1=Mon .. 7=Sun)."""
    if days is None:
        return list(ALL_DAYS_OF_WEEK)
    invalid = [d for d in days if not isinstance(d, int) or d < 1 or d > 7]
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Ngày trong tuần không hợp lệ: {invalid} (chỉ nhận 1..7)",
        )
    return sorted(set(days))


def _validate_door_and_user(
    db: Session,
    door_id: Optional[str],
    user_id: Optional[str],
) -> None:
    """Verify referenced Door and User exist before persisting an AccessRule."""
    if door_id is not None:
        door = db.query(Door).filter(Door.id == door_id, Door.is_deleted == False).first()
        if not door:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Cửa với ID '{door_id}' không tồn tại",
            )

    if user_id is not None:
        user = db.query(User).filter(User.id == user_id, User.is_deleted == False).first()
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Nhân viên với ID '{user_id}' không tồn tại",
            )

def _format_access_rule_response(rule: AccessRule) -> AccessRuleOut:
    """
    Format an AccessRule ORM instance into the AccessRuleOut response schema.

    Args:
        rule (AccessRule): Database access rule entity.

    Returns:
        AccessRuleOut: Validated output model.
    """
    return AccessRuleOut(
        id=str(rule.id),
        name=str(rule.name),
        description=str(rule.description) if rule.description else None,
        door_id=str(rule.door_id),
        door_name=getattr(rule.door, "name", None) if rule.door else None,
        user_id=str(rule.user_id) if rule.user_id else None,
        user_name=getattr(rule.user, "full_name", None) if rule.user else None,
        department=str(rule.department) if rule.department else None,
        start_time=str(rule.start_time or DEFAULT_START_TIME),
        end_time=str(rule.end_time or DEFAULT_END_TIME),
        allowed_days=list(rule.allowed_days) if isinstance(rule.allowed_days, (list, tuple)) else ALL_DAYS_OF_WEEK,
        is_active=bool(rule.is_active),
        created_at=rule.created_at,
        updated_at=rule.updated_at,
    )


_to_rule_out = _format_access_rule_response


# ─────────────────────────────────────────────────────────────────────────────
# API ROUTES
# ─────────────────────────────────────────────────────────────────────────────

@router.get("", response_model=List[AccessRuleOut])
def list_access_rules(
    door_id: Optional[str] = Query(None, description="Filter rules by specific door ID"),
    department: Optional[str] = Query(None, description="Filter rules by department name"),
    is_active: Optional[bool] = Query(None, description="Filter rules by active state"),
    current_user: User = Depends(require_permission("doors:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve all access control rules matching optional filter parameters.

    Args:
        door_id (Optional[str]): Target door ID.
        department (Optional[str]): Target department filter.
        is_active (Optional[bool]): Active flag filter.
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        List[AccessRuleOut]: Formatted access control rule list.
    """
    query = db.query(AccessRule)

    if door_id:
        query = query.filter(AccessRule.door_id == door_id)

    if department:
        query = query.filter(AccessRule.department.ilike(f"%{department.strip()}%"))

    if is_active is not None:
        query = query.filter(AccessRule.is_active == is_active)

    rules = query.order_by(AccessRule.created_at.desc()).all()
    return [_format_access_rule_response(r) for r in rules]


@router.post("", response_model=AccessRuleOut, status_code=status.HTTP_201_CREATED)
def create_access_rule(
    payload: AccessRuleCreate,
    current_user: User = Depends(require_permission("access_rules:manage")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Register a new access control rule for a designated door.

    Args:
        payload (AccessRuleCreate): Rule parameters.
        current_user (User): Authorized user (Admin or Security) performing rule creation.
        db (Session): Database session.

    Returns:
        AccessRuleOut: Created access rule entity.

    Raises:
        HTTPException: If door/user does not exist or schedule parameters are invalid.
    """
    clean_name = payload.name.strip()
    if not clean_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tên quy tắc truy cập không được để trống",
        )

    clean_user_id = _normalize_optional_str(payload.user_id)
    clean_department = _normalize_optional_str(payload.department)
    _validate_door_and_user(db, payload.door_id, clean_user_id)

    start_time = _normalize_time_str(payload.start_time, DEFAULT_START_TIME)
    end_time = _normalize_time_str(payload.end_time, DEFAULT_END_TIME)
    _validate_time_window(start_time, end_time)
    allowed_days = _validate_allowed_days(payload.allowed_days)

    # Create AccessRule entity and flush so rule.id is populated for AuditLog
    rule = AccessRule(
        name=clean_name,
        description=_normalize_optional_str(payload.description),
        door_id=payload.door_id,
        user_id=clean_user_id,
        department=clean_department,
        start_time=start_time,
        end_time=end_time,
        allowed_days=allowed_days,
        is_active=payload.is_active,
    )
    db.add(rule)
    db.flush()

    # Audit Log & Commit
    audit = AuditLog(
        action="ACCESS_RULE_CREATE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="access_rule",
        entity_id=rule.id,
        details={"name": rule.name, "door_id": rule.door_id, "department": rule.department},
    )
    db.add(audit)
    db.commit()
    db.refresh(rule)

    return _format_access_rule_response(rule)


@router.get("/{rule_id}", response_model=AccessRuleOut)
def get_access_rule(
    rule_id: str,
    current_user: User = Depends(require_permission("doors:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve single access rule details by rule ID.

    Args:
        rule_id (str): Unique rule identifier.
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        AccessRuleOut: Detailed rule configuration.

    Raises:
        HTTPException: If rule does not exist.
    """
    rule = db.query(AccessRule).filter(AccessRule.id == rule_id).first()
    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy quy tắc truy cập",
        )
    return _format_access_rule_response(rule)


@router.put("/{rule_id}", response_model=AccessRuleOut)
def update_access_rule(
    rule_id: str,
    payload: AccessRuleUpdate,
    current_user: User = Depends(require_permission("access_rules:manage")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Update access rule attributes, schedules, and active status.

    Args:
        rule_id (str): Rule identifier to update.
        payload (AccessRuleUpdate): Updated values.
        current_user (User): Authorized user (Admin or Security) executing update.
        db (Session): Database session.

    Returns:
        AccessRuleOut: Updated rule details.

    Raises:
        HTTPException: If rule/door/user does not exist or schedule parameters are invalid.
    """
    rule = db.query(AccessRule).filter(AccessRule.id == rule_id).first()
    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy quy tắc truy cập",
        )

    if payload.name is not None:
        clean_name = payload.name.strip()
        if not clean_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Tên quy tắc truy cập không được để trống",
            )
        rule.name = clean_name
    if payload.description is not None:
        rule.description = _normalize_optional_str(payload.description)
    if payload.door_id is not None:
        _validate_door_and_user(db, payload.door_id, None)
        rule.door_id = payload.door_id
    if payload.user_id is not None:
        clean_user_id = _normalize_optional_str(payload.user_id)
        _validate_door_and_user(db, None, clean_user_id)
        rule.user_id = clean_user_id
    if payload.department is not None:
        rule.department = _normalize_optional_str(payload.department)

    new_start = (
        _normalize_time_str(payload.start_time, DEFAULT_START_TIME)
        if payload.start_time is not None
        else rule.start_time
    )
    new_end = (
        _normalize_time_str(payload.end_time, DEFAULT_END_TIME)
        if payload.end_time is not None
        else rule.end_time
    )
    _validate_time_window(new_start, new_end)
    rule.start_time = new_start
    rule.end_time = new_end

    if payload.allowed_days is not None:
        rule.allowed_days = _validate_allowed_days(payload.allowed_days)
    if payload.is_active is not None:
        rule.is_active = payload.is_active

    audit = AuditLog(
        action="ACCESS_RULE_UPDATE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="access_rule",
        entity_id=rule.id,
        details={"name": rule.name, "is_active": rule.is_active},
    )
    db.add(audit)
    db.commit()
    db.refresh(rule)

    return _format_access_rule_response(rule)


@router.delete("/{rule_id}")
def delete_access_rule(
    rule_id: str,
    current_user: User = Depends(require_permission("access_rules:manage")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Remove an access control policy from the database.

    Args:
        rule_id (str): Rule identifier to remove.
        current_user (User): Admin performing deletion.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Confirmation message.

    Raises:
        HTTPException: If rule does not exist.
    """
    rule = db.query(AccessRule).filter(AccessRule.id == rule_id).first()
    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy quy tắc truy cập",
        )

    rule_name = rule.name
    db.delete(rule)

    audit = AuditLog(
        action="ACCESS_RULE_DELETE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="access_rule",
        entity_id=rule_id,
        details={"name": rule_name},
    )
    db.add(audit)
    db.commit()

    return {"success": True, "message": f"Đã xóa quy tắc truy cập '{rule_name}'"}
