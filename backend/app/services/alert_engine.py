"""
Phase 2 Alert Incident Engine for FaceGate AI.
Implements enterprise PACS/SOC incident lifecycle:
- P1..P4 priority classification & configurable SLA policies
- Incident correlation & deduplication (auto-promoting repeated P3 unknowns to P2)
- Strict state machine transitions with mandatory resolution evidence for P1/P2
- SLA breach detection & L1/L2 auto-escalation
- Full timeline audit trail & real-time WebSocket broadcasting
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models.alert import Alert, AlertTimeline, EscalationPolicy
from app.models.audit import AuditLog
from app.models.door import Door
from app.models.user import User
from app.services.notification_dispatcher import (
    create_in_app_notifications,
    dispatch_external_channels,
)
from app.services.snapshot_service import save_alert_snapshot
from app.websocket.manager import ws_manager

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS & DEFAULT P1-P4 POLICIES
# ─────────────────────────────────────────────────────────────────────────────

CLOSED_STATUSES = ("RESOLVED", "FALSE_POSITIVE")

DEFAULT_POLICIES: List[Dict[str, Any]] = [
    {
        "priority": "P1",
        "name": "Khẩn cấp tuyệt đối (Critical Security)",
        "ack_sla_seconds": 30,
        "resolve_sla_seconds": 300,
        "escalate_l1_role": "SECURITY",
        "escalate_l2_role": "ADMIN",
        "channels": ["WEBSOCKET", "IN_APP", "TELEGRAM", "WEBHOOK"],
        "playbook_steps": [
            "Tiếp nhận sự cố ngay (trong 30 giây) và giữ nguyên trạng thái khóa cứng cửa.",
            "Kiểm tra ảnh hiện trường (Snapshot) và mở Live Camera tại khu vực phát cảnh báo.",
            "Điều động bảo vệ gần nhất tới hiện trường hoặc liên hệ bộ đàm xác minh trực tiếp.",
            "Nhập biên bản kết luận (Xâm nhập thật / Lỗi cảm biến / Khẩn cấp) để đóng sự cố.",
        ],
    },
    {
        "priority": "P2",
        "name": "Nguy cơ cao (High Urgent)",
        "ack_sla_seconds": 120,
        "resolve_sla_seconds": 900,
        "escalate_l1_role": "SECURITY",
        "escalate_l2_role": "ADMIN",
        "channels": ["WEBSOCKET", "IN_APP", "TELEGRAM", "WEBHOOK"],
        "playbook_steps": [
            "Tiếp nhận trong vòng 2 phút; kiểm tra luồng Live Camera hoặc trạng thái cảm biến cửa.",
            "Nếu cửa giữ mở quá lâu: nhắc nhân viên đóng cửa hoặc khóa từ xa.",
            "Nếu người lạ lặp lại nhiều lần hoặc sai khu vực: yêu cầu bảo vệ kiểm tra thẻ khách.",
            "Nếu mất kết nối Camera/AI: kiểm tra nguồn PoE/dịch vụ và ghi chú nguyên nhân.",
        ],
    },
    {
        "priority": "P3",
        "name": "Cảnh báo vận hành (Medium Warning)",
        "ack_sla_seconds": 300,
        "resolve_sla_seconds": 1800,
        "escalate_l1_role": "SECURITY",
        "escalate_l2_role": "ADMIN",
        "channels": ["WEBSOCKET", "IN_APP"],
        "playbook_steps": [
            "Đối chiếu ảnh Snapshot để phân biệt khách vãng lai hay nhân viên chưa/quên đăng ký.",
            "Nếu đi nhóm đông người (MULTIPLE_FACES), hướng dẫn quét mặt từng người một.",
            "Xác nhận đóng sự cố hoặc cấp quyền tạm thời nếu là nhân viên tăng ca hợp lệ.",
        ],
    },
    {
        "priority": "P4",
        "name": "Thông tin / Cận ngưỡng (Low Info)",
        "ack_sla_seconds": 900,
        "resolve_sla_seconds": 86400,
        "escalate_l1_role": "SECURITY",
        "escalate_l2_role": "ADMIN",
        "channels": ["WEBSOCKET"],
        "playbook_steps": [
            "Đối chiếu ảnh vừa chụp với ảnh hồ sơ gốc (Master Photo) của nhân viên.",
            "Hỗ trợ mở cửa thủ công nếu khớp và đề xuất nhân viên cập nhật lại Face ID đa góc.",
        ],
    },
]

POLICY_MAP_DEFAULT: Dict[str, Dict[str, Any]] = {p["priority"]: p for p in DEFAULT_POLICIES}


# ─────────────────────────────────────────────────────────────────────────────
# IDEMPOTENT SCHEMA & POLICY INITIALIZATION
# ─────────────────────────────────────────────────────────────────────────────

def ensure_phase2_alert_schema(target_engine: Engine) -> None:
    """
    Idempotently add Phase 2 columns to existing `alerts` table and create
    `alert_timelines` + `escalation_policies` tables across PostgreSQL or SQLite.
    """
    try:
        from app.models.alert import AlertTimeline, EscalationPolicy  # noqa: F401
        AlertTimeline.__table__.create(bind=target_engine, checkfirst=True)
        EscalationPolicy.__table__.create(bind=target_engine, checkfirst=True)

        inspector = inspect(target_engine)
        if "alerts" not in inspector.get_table_names():
            return

        existing_cols = {c["name"] for c in inspector.get_columns("alerts")}
        dialect = target_engine.dialect.name
        ts_type = "TIMESTAMPTZ" if dialect == "postgresql" else "DATETIME"

        columns_to_add = [
            ("priority", "VARCHAR(10) NOT NULL DEFAULT 'P3'"),
            ("category", "VARCHAR(50) NOT NULL DEFAULT 'ACCESS_VIOLATION'"),
            ("access_log_id", "VARCHAR(36)"),
            ("occurrence_count", "INTEGER NOT NULL DEFAULT 1"),
            ("last_seen_at", ts_type),
            ("assigned_to_id", "VARCHAR(36)"),
            ("assigned_to", "VARCHAR(100)"),
            ("ack_due_at", ts_type),
            ("resolve_due_at", ts_type),
            ("escalation_level", "INTEGER NOT NULL DEFAULT 0"),
            ("escalated_at", ts_type),
            ("resolution_code", "VARCHAR(50)"),
            ("resolution_note", "TEXT"),
            ("mtta_seconds", "INTEGER"),
            ("mttr_seconds", "INTEGER"),
        ]

        with target_engine.begin() as conn:
            for col_name, col_def in columns_to_add:
                if col_name not in existing_cols:
                    if dialect == "postgresql":
                        conn.execute(text(f"ALTER TABLE alerts ADD COLUMN IF NOT EXISTS {col_name} {col_def};"))
                    else:
                        conn.execute(text(f"ALTER TABLE alerts ADD COLUMN {col_name} {col_def};"))
    except Exception as exc:
        logger.warning(f"Phase 2 alert schema check warning: {exc}")


def ensure_phase4_enterprise_schema(target_engine: Engine) -> None:
    """
    Idempotently ensure Phase 4 `sites`, `zones`, and `doors.zone_id` exist.
    """
    try:
        from app.models.site import Site, Zone  # noqa: F401
        Site.__table__.create(bind=target_engine, checkfirst=True)
        Zone.__table__.create(bind=target_engine, checkfirst=True)

        inspector = inspect(target_engine)
        if "doors" in inspector.get_table_names():
            door_cols = {c["name"] for c in inspector.get_columns("doors")}
            if "zone_id" not in door_cols:
                dialect = target_engine.dialect.name
                with target_engine.begin() as conn:
                    if dialect == "postgresql":
                        conn.execute(text("ALTER TABLE doors ADD COLUMN IF NOT EXISTS zone_id VARCHAR(36);"))
                    else:
                        conn.execute(text("ALTER TABLE doors ADD COLUMN zone_id VARCHAR(36);"))
    except Exception as exc:
        logger.warning(f"Phase 4 enterprise schema check warning: {exc}")


def ensure_default_policies(db: Session) -> List[EscalationPolicy]:
    """Ensure P1..P4 escalation policies exist in DB, seeding defaults if missing."""
    existing = {p.priority: p for p in db.query(EscalationPolicy).all()}
    created_any = False
    for cfg in DEFAULT_POLICIES:
        if cfg["priority"] not in existing:
            pol = EscalationPolicy(
                priority=cfg["priority"],
                name=cfg["name"],
                ack_sla_seconds=cfg["ack_sla_seconds"],
                resolve_sla_seconds=cfg["resolve_sla_seconds"],
                escalate_l1_role=cfg["escalate_l1_role"],
                escalate_l2_role=cfg["escalate_l2_role"],
                channels=list(cfg["channels"]),
                playbook_steps=list(cfg["playbook_steps"]),
                is_active=True,
            )
            db.add(pol)
            existing[cfg["priority"]] = pol
            created_any = True
    if created_any:
        db.commit()
    return [existing[k] for k in ("P1", "P2", "P3", "P4") if k in existing]


def get_policy_for_priority(db: Session, priority: str) -> Dict[str, Any]:
    """Retrieve SLA & playbook configuration for a priority tier."""
    prio = (priority or "P3").upper()
    row = db.query(EscalationPolicy).filter(EscalationPolicy.priority == prio).first()
    if row:
        return {
            "priority": row.priority,
            "name": row.name,
            "ack_sla_seconds": row.ack_sla_seconds,
            "resolve_sla_seconds": row.resolve_sla_seconds,
            "escalate_l1_role": row.escalate_l1_role,
            "escalate_l2_role": row.escalate_l2_role,
            "channels": list(row.channels or []),
            "playbook_steps": list(row.playbook_steps or []),
            "is_active": row.is_active,
        }
    return POLICY_MAP_DEFAULT.get(prio, POLICY_MAP_DEFAULT["P3"])


# ─────────────────────────────────────────────────────────────────────────────
# CLASSIFICATION & SERIALIZATION HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def classify_incident(
    event_code: str,
    door: Optional[Door] = None,
) -> Tuple[str, str, str]:
    """
    Map an incident event code, door sensitivity, and Security Zone level to (priority, severity, category).
    High-security doors ('server', 'vault') or zones ('HIGH_SECURITY', 'VAULT', 'RESTRICTED')
    elevate biometric/access alerts automatically.
    """
    code = (event_code or "").upper().strip()
    zone_level = ""
    try:
        if door is not None and getattr(door, "zone", None) is not None:
            zone_level = (door.zone.security_level or "").upper()
    except Exception:
        zone_level = ""

    is_sensitive_door = bool(
        (door and (door.door_type or "").lower() in ("server", "vault", "restricted"))
        or zone_level in ("RESTRICTED", "HIGH_SECURITY", "VAULT")
    )

    if code in ("FORCED_ENTRY", "DOOR_FORCED", "EMERGENCY_EVACUATE", "EMERGENCY_LOCKDOWN"):
        return ("P1", "CRITICAL", "PHYSICAL_SECURITY")

    if code in ("SPOOF_ATTEMPT", "LIVENESS_FAILED", "SPOOF_DETECTED"):
        return ("P1", "CRITICAL", "BIOMETRIC_SPOOF")

    if code in ("CAMERA_OFFLINE", "AI_SERVICE_DOWN", "DEVICE_OFFLINE"):
        return ("P2", "WARNING", "DEVICE_HEALTH" if code != "AI_SERVICE_DOWN" else "SYSTEM_AI")

    if code in ("DOOR_HELD_OPEN",):
        return ("P1" if is_sensitive_door else "P2", "CRITICAL" if is_sensitive_door else "WARNING", "PHYSICAL_SECURITY")

    if code in ("UNAUTHORIZED", "ACCESS_DENIED"):
        return ("P1" if is_sensitive_door else "P2", "CRITICAL" if is_sensitive_door else "WARNING", "ACCESS_VIOLATION")

    if code in ("UNKNOWN", "MULTIPLE_FACES", "INACTIVE_USER"):
        if is_sensitive_door:
            return ("P2", "WARNING", "ACCESS_VIOLATION")
        return ("P3", "WARNING", "ACCESS_VIOLATION")

    if code in ("MANUAL_VERIFY", "LOW_CONFIDENCE"):
        return ("P4", "INFO", "ACCESS_VIOLATION")

    return ("P3", "WARNING", "ACCESS_VIOLATION")


def _record_timeline(
    db: Session,
    alert_id: str,
    event_type: str,
    message: str,
    actor: Optional[User] = None,
    details: Optional[Dict[str, Any]] = None,
) -> AlertTimeline:
    entry = AlertTimeline(
        alert_id=alert_id,
        event_type=event_type,
        actor_id=actor.id if actor else None,
        actor_name=actor.full_name if actor else "Hệ thống SOC",
        message=message,
        details=details,
    )
    db.add(entry)
    return entry


def serialize_alert(alert: Alert, db: Optional[Session] = None) -> Dict[str, Any]:
    """Serialize Alert ORM instance into a rich dictionary compatible with AlertOut."""
    ts = alert.timestamp or datetime.now(timezone.utc)
    policy = get_policy_for_priority(db, alert.priority) if db is not None else POLICY_MAP_DEFAULT.get(alert.priority, POLICY_MAP_DEFAULT["P3"])
    return {
        "id": alert.id,
        "alert_type": alert.alert_type,
        "description": alert.description,
        "location": alert.location,
        "camera_id": alert.camera_id,
        "camera_name": alert.camera_name,
        "door_id": alert.door_id,
        "door_name": alert.door_name,
        "access_log_id": alert.access_log_id,
        "severity": alert.severity,
        "priority": alert.priority or "P3",
        "category": alert.category or "ACCESS_VIOLATION",
        "status": alert.status,
        "timestamp": ts,
        "time_str": ts.strftime("%H:%M %p"),
        "last_seen_at": alert.last_seen_at or ts,
        "occurrence_count": alert.occurrence_count or 1,
        "snapshot_url": alert.snapshot_url,
        "assigned_to_id": alert.assigned_to_id,
        "assigned_to": alert.assigned_to,
        "ack_due_at": alert.ack_due_at,
        "resolve_due_at": alert.resolve_due_at,
        "escalation_level": alert.escalation_level or 0,
        "escalated_at": alert.escalated_at,
        "acknowledged_by": alert.acknowledged_by,
        "acknowledged_at": alert.acknowledged_at,
        "resolved_at": alert.resolved_at,
        "resolution_code": alert.resolution_code,
        "resolution_note": alert.resolution_note,
        "mtta_seconds": alert.mtta_seconds,
        "mttr_seconds": alert.mttr_seconds,
        "playbook_steps": policy.get("playbook_steps", []),
    }


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Ensure a datetime is timezone-aware UTC for safe comparisons across SQLite/Postgres."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _schedule_async(coro: Any) -> None:
    """Safely schedule an async coroutine whether inside an active event loop or not."""
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(coro)
    except RuntimeError:
        if hasattr(coro, "close"):
            try:
                coro.close()
            except Exception:
                pass


def _serialize_alert_json_snapshot(alert: Alert, db: Optional[Session] = None) -> Dict[str, Any]:
    """Synchronously serialize an Alert into a detached JSON-safe dict before DB session closes."""
    payload = serialize_alert(alert, db=db)
    for dt_key in ("timestamp", "last_seen_at", "ack_due_at", "resolve_due_at", "escalated_at", "acknowledged_at", "resolved_at"):
        if isinstance(payload.get(dt_key), datetime):
            payload[dt_key] = payload[dt_key].isoformat()
    payload["title"] = alert.alert_type
    return payload


async def _broadcast_payload(event_type: str, payload: Dict[str, Any]) -> None:
    try:
        await ws_manager.broadcast({"type": event_type, "data": payload})
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# INCIDENT CREATION, CORRELATION & PROMOTION
# ─────────────────────────────────────────────────────────────────────────────

def create_or_correlate_incident(
    db: Session,
    *,
    event_code: str,
    alert_type: str,
    description: str,
    location: str,
    door: Optional[Door] = None,
    door_id: Optional[str] = None,
    door_name: Optional[str] = None,
    camera_id: Optional[str] = None,
    camera_name: Optional[str] = None,
    access_log_id: Optional[str] = None,
    image_base64: Optional[str] = None,
    now: Optional[datetime] = None,
    dedup_window_seconds: int = 120,
    promote_threshold: int = 3,
    commit: bool = True,
) -> Tuple[Alert, bool, bool]:
    """
    Create a new SLA-tracked Alert or correlate into an active open incident.
    - If an open incident of the same (door_id, alert_type) occurred within `dedup_window_seconds`,
      increments `occurrence_count`, updates `last_seen_at` & latest `snapshot_url`, and promotes
      P3 -> P2 when `occurrence_count >= promote_threshold`.
    - Otherwise creates a new Alert with SLA deadlines (`ack_due_at`, `resolve_due_at`).

    Returns:
        Tuple[Alert, bool, bool]: (alert, is_new, was_promoted)
    """
    ts = now or datetime.now(timezone.utc)
    target_door_id = door.id if door else door_id
    target_door_name = door.name if door else door_name
    priority, severity, category = classify_incident(event_code, door=door)

    # Check active incident correlation window
    existing: Optional[Alert] = None
    if dedup_window_seconds > 0:
        cutoff = ts - timedelta(seconds=dedup_window_seconds)
        query = db.query(Alert).filter(
            Alert.alert_type == alert_type,
            Alert.status.notin_(CLOSED_STATUSES),
            Alert.last_seen_at >= cutoff,
        )
        if target_door_id is not None:
            query = query.filter(Alert.door_id == target_door_id)
        else:
            query = query.filter(Alert.door_id.is_(None))
        existing = query.order_by(Alert.timestamp.desc()).first()

    if existing is not None:
        existing.occurrence_count = (existing.occurrence_count or 1) + 1
        existing.last_seen_at = ts
        if access_log_id:
            existing.access_log_id = access_log_id
        if image_base64:
            snap = save_alert_snapshot(image_base64)
            if snap:
                existing.snapshot_url = snap

        was_promoted = False
        if existing.priority == "P3" and existing.occurrence_count >= promote_threshold:
            existing.priority = "P2"
            existing.severity = "WARNING"
            pol = get_policy_for_priority(db, "P2")
            ts_utc = _ensure_utc(ts) or datetime.now(timezone.utc)
            new_ack = ts_utc + timedelta(seconds=pol["ack_sla_seconds"])
            new_res = ts_utc + timedelta(seconds=pol["resolve_sla_seconds"])
            existing_ack = _ensure_utc(existing.ack_due_at)
            existing_res = _ensure_utc(existing.resolve_due_at)
            existing.ack_due_at = min(existing_ack, new_ack) if existing_ack else new_ack
            existing.resolve_due_at = min(existing_res, new_res) if existing_res else new_res
            was_promoted = True
            _record_timeline(
                db,
                existing.id,
                "PROMOTED",
                f"Tự động nâng cấp P3 → P2 do lặp lại {existing.occurrence_count} lần trong {dedup_window_seconds}s.",
                details={"occurrence_count": existing.occurrence_count},
            )
            create_in_app_notifications(db, existing, event_label="NÂNG CẤP P2")
        else:
            _record_timeline(
                db,
                existing.id,
                "DEDUP_HIT",
                f"Gộp sự kiện lặp lại (lần thứ {existing.occurrence_count}) tại {target_door_name or location}.",
                details={"occurrence_count": existing.occurrence_count},
            )

        if commit:
            db.commit()
            db.refresh(existing)
            snapshot = _serialize_alert_json_snapshot(existing, db=db)
            _schedule_async(_broadcast_payload("ALERT_UPDATED", snapshot))
            if was_promoted:
                pol = get_policy_for_priority(db, existing.priority)
                _schedule_async(dispatch_external_channels(snapshot, pol.get("channels"), event_label="PROMOTED_P2"))
        return existing, False, was_promoted

    # Create brand-new SLA-tracked incident
    policy = get_policy_for_priority(db, priority)
    ack_due = ts + timedelta(seconds=int(policy["ack_sla_seconds"]))
    resolve_due = ts + timedelta(seconds=int(policy["resolve_sla_seconds"]))
    snapshot_url = save_alert_snapshot(image_base64) if image_base64 else None

    alert = Alert(
        alert_type=alert_type,
        description=description,
        location=location,
        camera_id=camera_id,
        camera_name=camera_name,
        door_id=target_door_id,
        door_name=target_door_name,
        access_log_id=access_log_id,
        severity=severity,
        priority=priority,
        category=category,
        status="UNRESOLVED",
        timestamp=ts,
        last_seen_at=ts,
        occurrence_count=1,
        snapshot_url=snapshot_url,
        ack_due_at=ack_due,
        resolve_due_at=resolve_due,
        escalation_level=0,
    )
    db.add(alert)
    db.flush()

    _record_timeline(
        db,
        alert.id,
        "CREATED",
        f"Khởi tạo sự cố {priority} ({category}) — SLA phản hồi {policy['ack_sla_seconds']}s, xử lý {policy['resolve_sla_seconds']}s.",
        details={"event_code": event_code, "priority": priority, "ack_due_at": ack_due.isoformat()},
    )

    if priority in ("P1", "P2"):
        create_in_app_notifications(db, alert, event_label="KHẨN CẤP" if priority == "P1" else "NGUY CƠ CAO")

    if commit:
        db.commit()
        db.refresh(alert)
        snapshot = _serialize_alert_json_snapshot(alert, db=db)
        _schedule_async(_broadcast_payload("ALERT_NEW", snapshot))
        if priority in ("P1", "P2"):
            _schedule_async(dispatch_external_channels(snapshot, policy.get("channels"), event_label=f"NEW_{priority}"))

    return alert, True, False


# ─────────────────────────────────────────────────────────────────────────────
# INCIDENT LIFECYCLE WORKFLOWS (ACK, ASSIGN, NOTE, RESOLVE, ESCALATE)
# ─────────────────────────────────────────────────────────────────────────────

def _compute_elapsed_seconds(start: Optional[datetime], end: datetime) -> Optional[int]:
    if not start:
        return None
    s = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
    e = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
    return max(0, int((e - s).total_seconds()))


def acknowledge_incident(
    db: Session,
    alert: Alert,
    actor: Optional[User],
    note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Alert:
    ts = now or datetime.now(timezone.utc)
    actor_name = actor.full_name if actor else "Admin"

    if alert.status in CLOSED_STATUSES:
        return alert

    if alert.status in ("UNRESOLVED", "ESCALATED", "PENDING"):
        alert.status = "INVESTIGATING"
    alert.acknowledged_by = actor_name
    if not alert.acknowledged_at:
        alert.acknowledged_at = ts
        alert.mtta_seconds = _compute_elapsed_seconds(alert.timestamp, ts)
    if not alert.assigned_to and actor:
        alert.assigned_to_id = actor.id
        alert.assigned_to = actor.full_name

    msg = f"{actor_name} đã tiếp nhận xử lý sự cố."
    if note and note.strip():
        msg = f"{msg} Ghi chú: {note.strip()}"
    _record_timeline(db, alert.id, "ACKNOWLEDGED", msg, actor=actor, details={"mtta_seconds": alert.mtta_seconds})

    db.add(
        AuditLog(
            action="ALERT_ACKNOWLEDGE",
            user_id=actor.id if actor else None,
            user_name=actor_name,
            entity_type="alert",
            entity_id=alert.id,
            details={"priority": alert.priority, "mtta_seconds": alert.mtta_seconds},
        )
    )
    db.commit()
    db.refresh(alert)
    return alert


def assign_incident(
    db: Session,
    alert: Alert,
    assignee: User,
    actor: Optional[User],
) -> Alert:
    actor_name = actor.full_name if actor else "Admin"
    alert.assigned_to_id = assignee.id
    alert.assigned_to = assignee.full_name
    if alert.status == "UNRESOLVED":
        alert.status = "INVESTIGATING"
        if not alert.acknowledged_at:
            now = datetime.now(timezone.utc)
            alert.acknowledged_at = now
            alert.acknowledged_by = actor_name
            alert.mtta_seconds = _compute_elapsed_seconds(alert.timestamp, now)

    _record_timeline(
        db,
        alert.id,
        "ASSIGNED",
        f"{actor_name} phân công cho {assignee.full_name} ({assignee.role}) xử lý.",
        actor=actor,
        details={"assigned_to_id": assignee.id, "assigned_to": assignee.full_name},
    )
    db.commit()
    db.refresh(alert)
    return alert


def add_incident_note(
    db: Session,
    alert: Alert,
    actor: Optional[User],
    note: str,
) -> AlertTimeline:
    entry = _record_timeline(
        db,
        alert.id,
        "NOTE_ADDED",
        note.strip(),
        actor=actor,
    )
    db.commit()
    db.refresh(entry)
    return entry


def resolve_incident(
    db: Session,
    alert: Alert,
    actor: Optional[User],
    resolution_code: Optional[str] = None,
    resolution_note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Alert:
    ts = now or datetime.now(timezone.utc)
    actor_name = actor.full_name if actor else "Admin"
    clean_note = resolution_note.strip() if resolution_note else None
    clean_code = (resolution_code or "CONFIRMED_THREAT").strip().upper()
    if clean_code not in ("CONFIRMED_THREAT", "AUTHORIZED_OVERRIDE", "HARDWARE_FAULT", "FALSE_POSITIVE", "AUTO_CLOSED"):
        clean_code = "CONFIRMED_THREAT"

    if (alert.priority in ("P1", "P2")) and (not clean_note or len(clean_note) < 3):
        raise ValueError(f"Sự cố mức {alert.priority} bắt buộc nhập ghi chú biên bản xử lý (tối thiểu 3 ký tự).")

    target_status = "FALSE_POSITIVE" if clean_code == "FALSE_POSITIVE" else "RESOLVED"
    alert.status = target_status
    alert.resolved_at = ts
    alert.acknowledged_by = alert.acknowledged_by or actor_name
    if not alert.acknowledged_at:
        alert.acknowledged_at = ts
        alert.mtta_seconds = _compute_elapsed_seconds(alert.timestamp, ts)
    alert.mttr_seconds = _compute_elapsed_seconds(alert.timestamp, ts)
    alert.resolution_code = clean_code
    alert.resolution_note = clean_note

    _record_timeline(
        db,
        alert.id,
        "FALSE_POSITIVE" if target_status == "FALSE_POSITIVE" else "RESOLVED",
        f"{actor_name} đóng sự cố [{clean_code}]" + (f": {clean_note}" if clean_note else "."),
        actor=actor,
        details={"resolution_code": clean_code, "mttr_seconds": alert.mttr_seconds},
    )

    db.add(
        AuditLog(
            action="ALERT_RESOLVE",
            user_id=actor.id if actor else None,
            user_name=actor_name,
            entity_type="alert",
            entity_id=alert.id,
            details={
                "alert_type": alert.alert_type,
                "priority": alert.priority,
                "severity": alert.severity,
                "resolution_code": clean_code,
                "resolution_note": clean_note,
                "mttr_seconds": alert.mttr_seconds,
            },
        )
    )
    db.commit()
    db.refresh(alert)
    return alert


def acknowledge_all_low_priority(
    db: Session,
    actor: Optional[User],
    now: Optional[datetime] = None,
) -> Tuple[int, int]:
    """
    Acknowledge unresolved P3/P4 alerts in batch.
    P1 and P2 incidents are intentionally skipped to prevent alert fatigue blind spots.

    Returns:
        Tuple[int, int]: (acknowledged_count, skipped_high_priority_count)
    """
    ts = now or datetime.now(timezone.utc)
    actor_name = actor.full_name if actor else "Admin"

    unresolved = db.query(Alert).filter(Alert.status == "UNRESOLVED").all()
    acked_count = 0
    skipped_high = 0

    for alert in unresolved:
        if (alert.priority or "P3") in ("P1", "P2"):
            skipped_high += 1
            continue
        alert.status = "INVESTIGATING"
        alert.acknowledged_by = actor_name
        alert.acknowledged_at = ts
        alert.mtta_seconds = _compute_elapsed_seconds(alert.timestamp, ts)
        _record_timeline(db, alert.id, "ACKNOWLEDGED", f"{actor_name} xác nhận hàng loạt ({alert.priority}).", actor=actor)
        acked_count += 1

    db.add(
        AuditLog(
            action="ALERT_ACKNOWLEDGE_ALL",
            user_id=actor.id if actor else None,
            user_name=actor_name,
            entity_type="alert",
            details={"acknowledged_count": acked_count, "skipped_p1_p2": skipped_high},
        )
    )
    db.commit()
    return acked_count, skipped_high


def process_sla_escalations(
    db: Session,
    now: Optional[datetime] = None,
) -> List[Alert]:
    """
    Scan open alerts for SLA breaches and perform L1 (ack overdue) / L2 (resolve overdue) escalation.
    Designed as a pure deterministic function so unit tests can pass synthetic timestamps.
    """
    ts = now or datetime.now(timezone.utc)
    open_alerts = db.query(Alert).filter(Alert.status.notin_(CLOSED_STATUSES)).all()
    escalated_alerts: List[Alert] = []

    def _aware(dt: Optional[datetime]) -> Optional[datetime]:
        if dt is None:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    for alert in open_alerts:
        ack_due = _aware(alert.ack_due_at)
        resolve_due = _aware(alert.resolve_due_at)
        level = alert.escalation_level or 0
        new_level = level
        reason = None

        if level < 2 and resolve_due is not None and ts > resolve_due:
            new_level = 2
            reason = f"Quá hạn SLA xử lý dứt điểm ({alert.priority}) — Leo thang Cấp 2 (Ban Giám đốc / Admin)."
        elif level < 1 and alert.acknowledged_at is None and ack_due is not None and ts > ack_due:
            new_level = 1
            reason = f"Quá hạn SLA tiếp nhận ({alert.priority}) — Leo thang Cấp 1 (Trưởng ca An ninh)."

        if new_level > level and reason:
            alert.escalation_level = new_level
            alert.escalated_at = ts
            alert.status = "ESCALATED"
            _record_timeline(
                db,
                alert.id,
                "ESCALATED",
                reason,
                details={"escalation_level": new_level, "priority": alert.priority},
            )
            policy = get_policy_for_priority(db, alert.priority)
            target_roles = [policy["escalate_l2_role"]] if new_level >= 2 else [policy["escalate_l1_role"], policy["escalate_l2_role"]]
            create_in_app_notifications(db, alert, event_label=f"LEO THANG CẤP {new_level}", target_roles=target_roles)
            escalated_alerts.append(alert)

    if escalated_alerts:
        db.commit()
        for al in escalated_alerts:
            db.refresh(al)
            snapshot = _serialize_alert_json_snapshot(al, db=db)
            _schedule_async(_broadcast_payload("ALERT_ESCALATED", snapshot))
            policy = get_policy_for_priority(db, al.priority)
            _schedule_async(
                dispatch_external_channels(
                    snapshot,
                    policy.get("channels"),
                    event_label=f"ESCALATED_L{al.escalation_level}",
                )
            )

    return escalated_alerts
