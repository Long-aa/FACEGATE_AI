"""
HR Attendance Adjustment / Exception model for FaceGate AI.
Stores approved leaves, business trips, WFH, excused late arrivals, and missed-punch completions.
"""
from datetime import datetime
from typing import Optional
import uuid

from sqlalchemy import DateTime, Float, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.session import Base


class AttendanceAdjustment(Base):
    __tablename__ = "attendance_adjustments"
    __table_args__ = (
        UniqueConstraint("employee_id", "work_date", name="uq_att_adj_emp_date"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    employee_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    work_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # YYYY-MM-DD
    adjustment_type: Mapped[str] = mapped_column(String(50), nullable=False)
    work_credit_override: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    custom_check_in: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    custom_check_out: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def __repr__(self) -> str:
        return f"<AttendanceAdjustment(employee_id='{self.employee_id}', work_date='{self.work_date}', type='{self.adjustment_type}')>"
