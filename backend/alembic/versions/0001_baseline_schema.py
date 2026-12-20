"""Baseline FaceGate AI schema (replaces startup DDL auto-healing).

Revision ID: 0001_baseline_schema
Revises:
Create Date: 2026-12-20
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

from app.database.session import Base
import app.models  # noqa: F401
from app.services.alert_engine import (
    ensure_phase2_alert_schema,
    ensure_phase4_enterprise_schema,
)
from app.services.hr_attendance_service import ensure_attendance_schema

revision: str = "0001_baseline_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for ext in ("uuid-ossp", "pgcrypto", "vector"):
            avail = bind.execute(
                text("SELECT 1 FROM pg_available_extensions WHERE name = :ext"),
                {"ext": ext},
            ).scalar()
            if avail:
                bind.execute(text(f'CREATE EXTENSION IF NOT EXISTS "{ext}";'))
    Base.metadata.create_all(bind=bind, checkfirst=True)
    ensure_phase2_alert_schema(bind)
    ensure_phase4_enterprise_schema(bind)
    ensure_attendance_schema(bind)


def downgrade() -> None:
    pass
