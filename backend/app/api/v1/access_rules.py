"""
Access rules management endpoints for FaceGate AI.
Allows defining time-based and department-based access control policies per door.
"""
from __future__ import annotations

from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.security import get_current_active_admin, get_current_user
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
ALL_DAYS_OF_WEEK: list[int] = [1, 2, 3, 4, 5, 6, 7]


# ─────────────────────────────────────────────────────────────────────────────
# SERIALIZATION HELPER
# ─────────────────────────────────────────────────────────────────────────────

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
    current_user: User = Depends(get_current_user),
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
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Register a new access control rule for a designated door.

    Args:
        payload (AccessRuleCreate): Rule parameters.
        current_user (User): Admin performing rule creation.
        db (Session): Database session.

    Returns:
        AccessRuleOut: Created access rule entity.

    Raises:
        HTTPException: If target door or specified user does not exist.
    """
    # 1. Validation: Verify door existence
    door = db.query(Door).filter(Door.id == payload.door_id).first()
    if not door:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cửa với ID '{payload.door_id}' không tồn tại",
        )

    # 2. Validation: Verify user existence if specified
    if payload.user_id:
        user = db.query(User).filter(User.id == payload.user_id).first()
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Nhân viên với ID '{payload.user_id}' không tồn tại",
            )

    # 3. Create AccessRule entity
    rule = AccessRule(
        name=payload.name,
        description=payload.description,
        door_id=payload.door_id,
        user_id=payload.user_id,
        department=payload.department,
        start_time=payload.start_time or DEFAULT_START_TIME,
        end_time=payload.end_time or DEFAULT_END_TIME,
        allowed_days=payload.allowed_days or ALL_DAYS_OF_WEEK,
        is_active=payload.is_active,
    )
    db.add(rule)

    # 4. Audit Log & Commit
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
    current_user: User = Depends(get_current_user),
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
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Update access rule attributes, schedules, and active status.

    Args:
        rule_id (str): Rule identifier to update.
        payload (AccessRuleUpdate): Updated values.
        current_user (User): Admin executing update.
        db (Session): Database session.

    Returns:
        AccessRuleOut: Updated rule details.

    Raises:
        HTTPException: If rule does not exist.
    """
    rule = db.query(AccessRule).filter(AccessRule.id == rule_id).first()
    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy quy tắc truy cập",
        )

    if payload.name is not None:
        rule.name = payload.name
    if payload.description is not None:
        rule.description = payload.description
    if payload.door_id is not None:
        rule.door_id = payload.door_id
    if payload.user_id is not None:
        rule.user_id = payload.user_id
    if payload.department is not None:
        rule.department = payload.department
    if payload.start_time is not None:
        rule.start_time = payload.start_time
    if payload.end_time is not None:
        rule.end_time = payload.end_time
    if payload.allowed_days is not None:
        rule.allowed_days = payload.allowed_days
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
    current_user: User = Depends(get_current_active_admin),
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
