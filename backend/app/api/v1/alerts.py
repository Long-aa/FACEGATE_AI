"""
Security alerts API endpoints for FaceGate AI.
Provides real alert monitoring, severity/status filtering, badge count calculation,
acknowledgement workflows, and resolution actions.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.security import get_current_active_admin, require_permission
from app.database.session import get_db
from app.models.alert import Alert
from app.models.audit import AuditLog
from app.models.user import User
from app.schemas.common import AlertListResponse, AlertOut

router = APIRouter()

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

STATUS_UNRESOLVED: str = "UNRESOLVED"
STATUS_INVESTIGATING: str = "INVESTIGATING"
STATUS_RESOLVED: str = "RESOLVED"
SEVERITY_CRITICAL: str = "CRITICAL"
SEVERITY_WARNING: str = "WARNING"
SEVERITY_INFO: str = "INFO"


# ─────────────────────────────────────────────────────────────────────────────
# SERIALIZATION HELPER
# ─────────────────────────────────────────────────────────────────────────────

def _format_alert_response(alert: Alert) -> AlertOut:
    """
    Format an Alert ORM instance into the standardized AlertOut schema.

    Args:
        alert (Alert): Database alert entity.

    Returns:
        AlertOut: Validated output model.
    """
    ts = alert.timestamp or datetime.now(timezone.utc)
    return AlertOut(
        id=alert.id,
        alert_type=alert.alert_type,
        description=alert.description,
        location=alert.location,
        camera_id=alert.camera_id,
        camera_name=alert.camera_name,
        door_id=alert.door_id,
        door_name=alert.door_name,
        severity=alert.severity,
        status=alert.status,
        timestamp=ts,
        time_str=ts.strftime("%H:%M %p"),
        acknowledged_by=alert.acknowledged_by,
        resolved_at=alert.resolved_at,
    )


_to_alert_out = _format_alert_response


# ─────────────────────────────────────────────────────────────────────────────
# API ROUTES
# ─────────────────────────────────────────────────────────────────────────────

@router.get("", response_model=AlertListResponse)
def list_alerts(
    severity: Optional[str] = Query(None, description="CRITICAL, WARNING, INFO"),
    status: Optional[str] = Query(None, description="UNRESOLVED, INVESTIGATING, PENDING, RESOLVED"),
    time_range: Optional[str] = Query(None, description="24h, 7d, all"),
    limit: Optional[int] = Query(None, ge=1, le=1000, description="Max alerts to return"),
    current_user: User = Depends(require_permission("alerts:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve security alerts with multi-criteria filtering and aggregate status counts.

    Args:
        severity (Optional[str]): Severity level filter.
        status (Optional[str]): Alert status filter.
        time_range (Optional[str]): Time horizon filter.
        limit (Optional[int]): Max records limit.
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        AlertListResponse: Formatted alerts and aggregate counters.
    """
    query = db.query(Alert)

    if severity:
        query = query.filter(Alert.severity == severity.strip())
    if status:
        query = query.filter(Alert.status == status.strip())

    query = query.order_by(Alert.timestamp.desc())
    if limit:
        query = query.limit(limit)

    alerts = query.all()

    # Aggregate counts across all alerts in DB
    total = db.query(Alert).count()
    unresolved_count = db.query(Alert).filter(Alert.status == STATUS_UNRESOLVED).count()
    critical_count = db.query(Alert).filter(Alert.severity == SEVERITY_CRITICAL).count()
    warning_count = db.query(Alert).filter(Alert.severity == SEVERITY_WARNING).count()
    info_count = db.query(Alert).filter(Alert.severity == SEVERITY_INFO).count()

    return AlertListResponse(
        items=[_format_alert_response(a) for a in alerts],
        total=total,
        unresolved_count=unresolved_count,
        critical_count=critical_count,
        warning_count=warning_count,
        info_count=info_count,
    )


@router.get("/unresolved-count")
def get_unresolved_alerts_count(
    current_user: User = Depends(require_permission("alerts:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Calculate the total number of unresolved alerts for real-time UI notification badge.

    Args:
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        Dict[str, int]: Exact count of unresolved alerts.
    """
    count = db.query(Alert).filter(Alert.status == STATUS_UNRESOLVED).count()
    return {"count": count}


@router.put("/{alert_id}/resolve", response_model=AlertOut)
def resolve_alert(
    alert_id: str,
    current_user: Optional[User] = Depends(require_permission("alerts:resolve")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Mark a specific security alert as RESOLVED and persist resolving actor.

    Args:
        alert_id (str): Alert identifier to resolve.
        current_user (Optional[User]): Operator session.
        db (Session): Database session.

    Returns:
        AlertOut: Updated alert entity.

    Raises:
        HTTPException: If alert not found.
    """
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cảnh báo",
        )

    now = datetime.now(timezone.utc)
    user_name = current_user.full_name if current_user else "Admin"

    alert.status = STATUS_RESOLVED
    alert.resolved_at = now
    alert.acknowledged_by = user_name

    audit = AuditLog(
        action="ALERT_RESOLVE",
        user_id=current_user.id if current_user else None,
        user_name=user_name,
        entity_type="alert",
        entity_id=alert.id,
        details={"alert_type": alert.alert_type, "severity": alert.severity},
    )
    db.add(audit)
    db.commit()
    db.refresh(alert)

    return _format_alert_response(alert)


@router.put("/acknowledge-all")
def acknowledge_all_alerts(
    current_user: Optional[User] = Depends(require_permission("alerts:resolve")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Acknowledge all unresolved alerts in batch and transition status to INVESTIGATING.

    Args:
        current_user (Optional[User]): Operator session.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Acknowledged count report.
    """
    now = datetime.now(timezone.utc)
    user_name = current_user.full_name if current_user else "Admin"

    unresolved_alerts = db.query(Alert).filter(Alert.status == STATUS_UNRESOLVED).all()
    count = len(unresolved_alerts)

    for alert in unresolved_alerts:
        alert.status = STATUS_INVESTIGATING
        alert.acknowledged_by = user_name
        alert.acknowledged_at = now

    audit = AuditLog(
        action="ALERT_ACKNOWLEDGE_ALL",
        user_id=current_user.id if current_user else None,
        user_name=user_name,
        entity_type="alert",
        details={"count": count},
    )
    db.add(audit)
    db.commit()

    return {"success": True, "acknowledged_count": count}


@router.delete("/{alert_id}")
def delete_alert(
    alert_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Delete an alert record permanently.

    Args:
        alert_id (str): Alert identifier to remove.
        current_user (User): Admin session.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Confirmation message.

    Raises:
        HTTPException: If alert not found.
    """
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cảnh báo",
        )

    db.delete(alert)
    db.commit()

    return {"success": True, "message": "Đã xóa cảnh báo"}
