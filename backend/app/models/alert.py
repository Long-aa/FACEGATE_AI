"""
Security alert, incident timeline, and SLA escalation policy models for FaceGate AI.
"""
from datetime import datetime
from typing import Any, List, Optional
import uuid
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.session import Base


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    alert_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    location: Mapped[str] = mapped_column(String(255), nullable=False)

    camera_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("cameras.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    camera_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    door_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("doors.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    door_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    access_log_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("access_logs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Severity kept for backward compatibility (CRITICAL, WARNING, INFO)
    severity: Mapped[str] = mapped_column(String(50), default="WARNING", nullable=False, index=True)
    # Priority for SOC SLA tiers (P1, P2, P3, P4)
    priority: Mapped[str] = mapped_column(String(10), default="P3", nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(50), default="ACCESS_VIOLATION", nullable=False, index=True)
    # Status: UNRESOLVED, INVESTIGATING, ESCALATED, PENDING, RESOLVED, FALSE_POSITIVE
    status: Mapped[str] = mapped_column(String(50), default="UNRESOLVED", nullable=False, index=True)

    timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now())
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    snapshot_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    assigned_to_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    assigned_to: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    ack_due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    resolve_due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    escalation_level: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    escalated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    acknowledged_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    resolution_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mtta_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    mttr_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    camera: Mapped[Optional[Any]] = relationship("Camera", back_populates="alerts")
    door: Mapped[Optional[Any]] = relationship("Door", back_populates="alerts")
    timelines: Mapped[List["AlertTimeline"]] = relationship(
        "AlertTimeline",
        back_populates="alert",
        cascade="all, delete-orphan",
        order_by="AlertTimeline.created_at.asc()",
    )

    def __repr__(self) -> str:
        return f"<Alert(id='{self.id}', priority='{self.priority}', type='{self.alert_type}', status='{self.status}')>"


class AlertTimeline(Base):
    __tablename__ = "alert_timelines"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    alert_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("alerts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    actor_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    actor_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[Any] = mapped_column("metadata", JSONB, nullable=True)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)

    alert: Mapped["Alert"] = relationship("Alert", back_populates="timelines")


class EscalationPolicy(Base):
    __tablename__ = "escalation_policies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    priority: Mapped[str] = mapped_column(String(10), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    ack_sla_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    resolve_sla_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    escalate_l1_role: Mapped[str] = mapped_column(String(50), default="SECURITY", nullable=False)
    escalate_l2_role: Mapped[str] = mapped_column(String(50), default="ADMIN", nullable=False)
    channels: Mapped[Any] = mapped_column(JSONB, default=list, nullable=False)
    playbook_steps: Mapped[Any] = mapped_column(JSONB, default=list, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
