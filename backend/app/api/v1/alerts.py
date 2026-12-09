"""
Security alerts & SOC incident management API endpoints for FaceGate AI (Phase 2).
Provides P1-P4 priority filtering, SLA policy management, timeline audit trail,
operator assignment, acknowledgement workflows, and resolution validation.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.core.security import get_current_active_admin, require_permission
from app.database.session import get_db
from app.models.alert import Alert, AlertTimeline, EscalationPolicy
from app.models.user import User
from app.schemas.common import (
    AlertAssignRequest,
    AlertDetailOut,
    AlertListResponse,
    AlertNoteRequest,
    AlertOut,
    AlertResolveRequest,
    AlertSlaMetricsOut,
    AlertTimelineOut,
    EscalationPolicyOut,
    EscalationPolicyUpdate,
)
from app.services.alert_engine import (
    CLOSED_STATUSES,
    acknowledge_all_low_priority,
    acknowledge_incident,
    add_incident_note,
    assign_incident,
    ensure_default_policies,
    resolve_incident,
    serialize_alert,
)
from app.websocket.manager import ws_manager

router = APIRouter()

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

STATUS_UNRESOLVED: str = "UNRESOLVED"
STATUS_INVESTIGATING: str = "INVESTIGATING"
STATUS_ESCALATED: str = "ESCALATED"
STATUS_RESOLVED: str = "RESOLVED"
SEVERITY_CRITICAL: str = "CRITICAL"
SEVERITY_WARNING: str = "WARNING"
SEVERITY_INFO: str = "INFO"


def _format_alert_response(alert: Alert, db: Optional[Session] = None) -> AlertOut:
    return AlertOut(**serialize_alert(alert, db=db))


_to_alert_out = _format_alert_response


def _resolve_time_cutoff(time_range: Optional[str]) -> Optional[datetime]:
    """Compute UTC cutoff datetime for supported alert time_range filters."""
    if not time_range:
        return None
    normalized = time_range.strip().lower()
    now = datetime.now(timezone.utc)
    if normalized == "24h":
        return now - timedelta(hours=24)
    if normalized == "7d":
        return now - timedelta(days=7)
    if normalized == "30d":
        return now - timedelta(days=30)
    return None


def _is_sla_breached(alert: Alert, now: datetime) -> bool:
    if alert.status in CLOSED_STATUSES:
        return False
    for due in (alert.ack_due_at, alert.resolve_due_at):
        if due is None:
            continue
        due_aware = due if due.tzinfo else due.replace(tzinfo=timezone.utc)
        if alert.acknowledged_at is not None and due == alert.ack_due_at:
            continue
        if now > due_aware:
            return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# STATIC SUB-ROUTES (MUST APPEAR BEFORE /{alert_id})
# ─────────────────────────────────────────────────────────────────────────────

@router.get("", response_model=AlertListResponse)
def list_alerts(
    severity: Optional[str] = Query(None, description="CRITICAL, WARNING, INFO"),
    priority: Optional[str] = Query(None, description="P1, P2, P3, P4"),
    category: Optional[str] = Query(None, description="PHYSICAL_SECURITY, BIOMETRIC_SPOOF, ACCESS_VIOLATION, DEVICE_HEALTH, SYSTEM_AI"),
    status: Optional[str] = Query(None, description="UNRESOLVED, INVESTIGATING, ESCALATED, PENDING, RESOLVED, FALSE_POSITIVE"),
    time_range: Optional[str] = Query(None, description="24h, 7d, 30d, all"),
    limit: Optional[int] = Query(None, ge=1, le=1000, description="Max alerts to return"),
    current_user: User = Depends(require_permission("alerts:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve security alerts with multi-criteria filtering and P1-P4/SLA aggregate counts."""
    ensure_default_policies(db)
    now = datetime.now(timezone.utc)
    base_query = db.query(Alert)
    cutoff = _resolve_time_cutoff(time_range)
    if cutoff is not None:
        base_query = base_query.filter(Alert.timestamp >= cutoff)

    query = base_query
    if severity:
        query = query.filter(Alert.severity == severity.strip().upper())
    if priority:
        query = query.filter(Alert.priority == priority.strip().upper())
    if category:
        query = query.filter(Alert.category == category.strip().upper())
    if status:
        query = query.filter(Alert.status == status.strip().upper())

    query = query.order_by(Alert.timestamp.desc())
    if limit:
        query = query.limit(limit)

    alerts = query.all()

    agg_row = (
        base_query.with_entities(
            func.count(Alert.id).label("total"),
            func.sum(case((Alert.status.in_([STATUS_UNRESOLVED, STATUS_ESCALATED]), 1), else_=0)).label("unresolved"),
            func.sum(case((Alert.severity == SEVERITY_CRITICAL, 1), else_=0)).label("critical"),
            func.sum(case((Alert.severity == SEVERITY_WARNING, 1), else_=0)).label("warning"),
            func.sum(case((Alert.severity == SEVERITY_INFO, 1), else_=0)).label("info"),
            func.sum(case((func.coalesce(Alert.priority, "P3") == "P1", 1), else_=0)).label("p1"),
            func.sum(case((func.coalesce(Alert.priority, "P3") == "P2", 1), else_=0)).label("p2"),
            func.sum(case((func.coalesce(Alert.priority, "P3") == "P3", 1), else_=0)).label("p3"),
            func.sum(case((func.coalesce(Alert.priority, "P3") == "P4", 1), else_=0)).label("p4"),
            func.sum(case((Alert.status == STATUS_ESCALATED, 1), else_=0)).label("escalated"),
        )
        .one()
    )

    total = int(agg_row.total or 0)
    unresolved_count = int(agg_row.unresolved or 0)
    critical_count = int(agg_row.critical or 0)
    warning_count = int(agg_row.warning or 0)
    info_count = int(agg_row.info or 0)
    p1_count = int(agg_row.p1 or 0)
    p2_count = int(agg_row.p2 or 0)
    p3_count = int(agg_row.p3 or 0)
    p4_count = int(agg_row.p4 or 0)
    escalated_count = int(agg_row.escalated or 0)

    open_due_alerts = (
        base_query.filter(
            Alert.status.notin_(CLOSED_STATUSES),
            (Alert.ack_due_at.isnot(None)) | (Alert.resolve_due_at.isnot(None)),
        ).all()
    )
    sla_breached_count = sum(1 for a in open_due_alerts if _is_sla_breached(a, now))

    return AlertListResponse(
        items=[_format_alert_response(a, db=db) for a in alerts],
        total=total,
        unresolved_count=unresolved_count,
        critical_count=critical_count,
        warning_count=warning_count,
        info_count=info_count,
        p1_count=p1_count,
        p2_count=p2_count,
        p3_count=p3_count,
        p4_count=p4_count,
        escalated_count=escalated_count,
        sla_breached_count=sla_breached_count,
    )


@router.get("/unresolved-count")
def get_unresolved_alerts_count(
    current_user: User = Depends(require_permission("alerts:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Calculate the total number of open/escalated alerts for real-time UI notification badge."""
    count = db.query(Alert).filter(Alert.status.in_([STATUS_UNRESOLVED, STATUS_ESCALATED])).count()
    return {"count": count}


@router.get("/policies", response_model=List[EscalationPolicyOut])
def list_escalation_policies(
    current_user: User = Depends(require_permission("alerts:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Return configured P1-P4 SLA & escalation policies."""
    policies = ensure_default_policies(db)
    return [EscalationPolicyOut.model_validate(p) for p in policies]


@router.put("/policies/{priority}", response_model=EscalationPolicyOut)
def update_escalation_policy(
    priority: str,
    payload: EscalationPolicyUpdate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Update SLA thresholds, channels, or playbook steps for a priority tier (Admin only)."""
    ensure_default_policies(db)
    prio = priority.strip().upper()
    pol = db.query(EscalationPolicy).filter(EscalationPolicy.priority == prio).first()
    if not pol:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy chính sách {prio}")

    if payload.name is not None:
        pol.name = payload.name
    if payload.ack_sla_seconds is not None:
        pol.ack_sla_seconds = payload.ack_sla_seconds
    if payload.resolve_sla_seconds is not None:
        pol.resolve_sla_seconds = payload.resolve_sla_seconds
    if payload.escalate_l1_role is not None:
        pol.escalate_l1_role = payload.escalate_l1_role
    if payload.escalate_l2_role is not None:
        pol.escalate_l2_role = payload.escalate_l2_role
    if payload.channels is not None:
        pol.channels = payload.channels
    if payload.playbook_steps is not None:
        pol.playbook_steps = payload.playbook_steps
    if payload.is_active is not None:
        pol.is_active = payload.is_active

    db.commit()
    db.refresh(pol)
    return EscalationPolicyOut.model_validate(pol)


@router.get("/sla-metrics", response_model=AlertSlaMetricsOut)
def get_sla_metrics(
    time_range: Optional[str] = Query("7d", description="24h, 7d, 30d, all"),
    current_user: User = Depends(require_permission("alerts:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Compute real-time SOC SLA metrics (MTTA, MTTR, SLA compliance %)."""
    ensure_default_policies(db)
    query = db.query(Alert)
    cutoff = _resolve_time_cutoff(time_range)
    if cutoff is not None:
        query = query.filter(Alert.timestamp >= cutoff)
    items = query.all()

    total_alerts = len(items)
    open_alerts = sum(1 for a in items if a.status not in CLOSED_STATUSES)
    escalated_alerts = sum(1 for a in items if (a.escalation_level or 0) > 0 or a.status == STATUS_ESCALATED)
    resolved_items = [a for a in items if a.status in CLOSED_STATUSES]

    mtta_vals = [a.mtta_seconds for a in items if a.mtta_seconds is not None]
    mttr_vals = [a.mttr_seconds for a in resolved_items if a.mttr_seconds is not None]
    avg_mtta = round(sum(mtta_vals) / len(mtta_vals), 1) if mtta_vals else None
    avg_mttr = round(sum(mttr_vals) / len(mttr_vals), 1) if mttr_vals else None

    compliant = 0
    for a in resolved_items:
        if a.resolve_due_at and a.resolved_at:
            due = a.resolve_due_at if a.resolve_due_at.tzinfo else a.resolve_due_at.replace(tzinfo=timezone.utc)
            res_at = a.resolved_at if a.resolved_at.tzinfo else a.resolved_at.replace(tzinfo=timezone.utc)
            if res_at <= due:
                compliant += 1
        elif (a.escalation_level or 0) == 0:
            compliant += 1

    sla_compliance_rate = round((compliant / len(resolved_items)) * 100.0, 1) if resolved_items else 100.0
    by_priority = {
        p: sum(1 for a in items if (a.priority or "P3") == p)
        for p in ("P1", "P2", "P3", "P4")
    }

    return AlertSlaMetricsOut(
        total_alerts=total_alerts,
        open_alerts=open_alerts,
        escalated_alerts=escalated_alerts,
        resolved_alerts=len(resolved_items),
        avg_mtta_seconds=avg_mtta,
        avg_mttr_seconds=avg_mttr,
        sla_compliance_rate=sla_compliance_rate,
        by_priority=by_priority,
    )


@router.get("/operators")
def list_alert_operators(
    current_user: User = Depends(require_permission("alerts:view")),
    db: Session = Depends(get_db),
) -> Any:
    """List active ADMIN/SECURITY operators available for incident assignment."""
    users = db.query(User).filter(User.is_deleted == False, User.status == "ACTIVE").all()
    ops = [
        {"id": u.id, "full_name": u.full_name, "role": u.role, "employee_id": u.employee_id}
        for u in users
        if (u.role or "").upper() in ("ADMIN", "SUPERADMIN", "SECURITY")
    ]
    return ops


@router.put("/acknowledge-all")
async def acknowledge_all_alerts(
    current_user: Optional[User] = Depends(require_permission("alerts:resolve")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Acknowledge unresolved P3/P4 alerts in batch.
    P1 and P2 alerts are intentionally skipped so critical threats require individual triage.
    """
    acked_count, skipped_high = acknowledge_all_low_priority(db, current_user)

    try:
        user_name = current_user.full_name if current_user else "Admin"
        await ws_manager.broadcast({
            "type": "ALERT_ACKNOWLEDGED_ALL",
            "data": {
                "acknowledged_count": acked_count,
                "skipped_high_priority_count": skipped_high,
                "acknowledged_by": user_name,
            },
        })
    except Exception:
        pass

    return {
        "success": True,
        "acknowledged_count": acked_count,
        "skipped_high_priority_count": skipped_high,
    }


# ─────────────────────────────────────────────────────────────────────────────
# SINGLE-INCIDENT ROUTES
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/{alert_id}", response_model=AlertDetailOut)
def get_alert_detail(
    alert_id: str,
    current_user: User = Depends(require_permission("alerts:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve a single incident along with its full audit timeline and SOC playbook."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cảnh báo")

    timelines = (
        db.query(AlertTimeline)
        .filter(AlertTimeline.alert_id == alert.id)
        .order_by(AlertTimeline.created_at.asc())
        .all()
    )
    payload = serialize_alert(alert, db=db)
    payload["timelines"] = [AlertTimelineOut.model_validate(t) for t in timelines]
    return AlertDetailOut(**payload)


@router.put("/{alert_id}/acknowledge", response_model=AlertOut)
async def acknowledge_alert(
    alert_id: str,
    current_user: Optional[User] = Depends(require_permission("alerts:resolve")),
    db: Session = Depends(get_db),
) -> Any:
    """Acknowledge a single alert, compute MTTA, and transition status to INVESTIGATING."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cảnh báo")

    updated = acknowledge_incident(db, alert, current_user)
    out = _format_alert_response(updated, db=db)
    try:
        await ws_manager.broadcast({"type": "ALERT_UPDATED", "data": out.model_dump(mode="json")})
    except Exception:
        pass
    return out


@router.put("/{alert_id}/assign", response_model=AlertOut)
async def assign_alert(
    alert_id: str,
    payload: AlertAssignRequest,
    current_user: Optional[User] = Depends(require_permission("alerts:resolve")),
    db: Session = Depends(get_db),
) -> Any:
    """Assign an open security incident to an on-duty operator."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cảnh báo")

    assignee = db.query(User).filter(User.id == payload.assigned_to_id, User.is_deleted == False).first()
    if not assignee:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy nhân sự được phân công")

    updated = assign_incident(db, alert, assignee, current_user)
    out = _format_alert_response(updated, db=db)
    try:
        await ws_manager.broadcast({"type": "ALERT_UPDATED", "data": out.model_dump(mode="json")})
    except Exception:
        pass
    return out


@router.post("/{alert_id}/notes", response_model=AlertTimelineOut)
async def add_alert_note(
    alert_id: str,
    payload: AlertNoteRequest,
    current_user: Optional[User] = Depends(require_permission("alerts:resolve")),
    db: Session = Depends(get_db),
) -> Any:
    """Append an operator investigation note to an alert's timeline."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cảnh báo")

    entry = add_incident_note(db, alert, current_user, payload.note)
    try:
        out = _format_alert_response(alert, db=db)
        await ws_manager.broadcast({"type": "ALERT_UPDATED", "data": out.model_dump(mode="json")})
    except Exception:
        pass
    return AlertTimelineOut.model_validate(entry)


@router.put("/{alert_id}/resolve", response_model=AlertOut)
async def resolve_alert(
    alert_id: str,
    payload: Optional[AlertResolveRequest] = Body(default=None),
    current_user: Optional[User] = Depends(require_permission("alerts:resolve")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Resolve or mark an alert as FALSE_POSITIVE.
    P1 and P2 incidents require a resolution note for compliance audit.
    """
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cảnh báo")

    try:
        updated = resolve_incident(
            db,
            alert,
            current_user,
            resolution_code=payload.resolution_code if payload else None,
            resolution_note=payload.notes if payload else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    out = _format_alert_response(updated, db=db)
    try:
        await ws_manager.broadcast({"type": "ALERT_UPDATED", "data": out.model_dump(mode="json")})
    except Exception:
        pass
    return out


@router.delete("/{alert_id}")
def delete_alert(
    alert_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Delete an alert record permanently (Admin only)."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cảnh báo")

    db.delete(alert)
    db.commit()
    return {"success": True, "message": "Đã xóa cảnh báo"}
