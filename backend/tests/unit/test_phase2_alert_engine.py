"""
Phase 2 Automated Tests:
- P1..P4 classification & sensitive-door elevation
- Incident correlation / deduplication & P3 -> P2 auto-promotion
- Deterministic L1/L2 SLA breach auto-escalation
- Mandatory resolution notes for P1/P2 & MTTA/MTTR metrics
- Batch acknowledge-all skipping P1/P2
- Assign, timeline notes, policies CRUD + RBAC, and Watchdog AI health alert
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.models.access_log import AccessLog  # noqa: E402
from app.models.face import Vector  # noqa: E402


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type, _compiler, **_kw):
    return "JSON"


@compiles(ARRAY, "sqlite")
def _compile_array_sqlite(_type, _compiler, **_kw):
    return "TEXT"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(_type, _compiler, **_kw):
    return "TEXT"


AccessLog.__table__.c.log_number.server_default = None
AccessLog.__table__.c.log_number.default = None

from app.core.security import get_current_user, get_current_user_or_service  # noqa: E402
from app.database.session import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.alert import Alert, AlertTimeline  # noqa: E402
from app.models.camera import Camera  # noqa: E402
from app.models.door import Door  # noqa: E402
from app.models.notification import Notification  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.alert_engine import (  # noqa: E402
    classify_incident,
    create_or_correlate_incident,
    ensure_default_policies,
    ensure_phase2_alert_schema,
    process_sla_escalations,
)
from app.services.alert_watchdog import AlertWatchdog  # noqa: E402
from app.api.v1 import alerts as alerts_api  # noqa: E402
from app.api.v1 import recognition as recognition_api  # noqa: E402


class Phase2AlertEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        ensure_phase2_alert_schema(self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db = self.SessionLocal()
        ensure_default_policies(self.db)

        self.admin_user = User(
            id="user-admin-1",
            employee_id="EMP-0001",
            email="admin@facegate.ai",
            full_name="Admin SOC",
            role="ADMIN",
            status="ACTIVE",
            is_deleted=False,
        )
        self.security_user = User(
            id="user-sec-1",
            employee_id="EMP-0002",
            email="sec@facegate.ai",
            full_name="Bảo vệ Ca 1",
            role="SECURITY",
            status="ACTIVE",
            is_deleted=False,
        )
        self.lobby_door = Door(
            id="door-lobby",
            door_code="DOOR-01",
            name="Cửa chính Lobby",
            location="Tầng 1",
            door_type="entrance",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        self.server_door = Door(
            id="door-server",
            door_code="DOOR-02",
            name="Phòng Server B",
            location="Tầng 3",
            door_type="server",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        self.cam = Camera(
            id="cam-1",
            camera_code="CAM-01",
            name="Camera Lobby",
            location="Tầng 1",
            door_id="door-lobby",
            status="Online",
            is_deleted=False,
        )
        self.db.add_all([self.admin_user, self.security_user, self.lobby_door, self.server_door, self.cam])
        self.db.commit()

        self.current_test_user = self.admin_user

        def _override_get_db():
            session = self.SessionLocal()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_current_user] = lambda: self.current_test_user
        app.dependency_overrides[get_current_user_or_service] = lambda: self.current_test_user

        recognition_api.alert_throttler.reset()
        recognition_api.alert_throttler._redis_retry_after = float("inf")
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def test_classification_and_sensitive_door_elevation(self) -> None:
        self.assertEqual(classify_incident("FORCED_ENTRY", self.lobby_door), ("P1", "CRITICAL", "PHYSICAL_SECURITY"))
        self.assertEqual(classify_incident("SPOOF_ATTEMPT", self.lobby_door), ("P1", "CRITICAL", "BIOMETRIC_SPOOF"))
        self.assertEqual(classify_incident("UNKNOWN", self.lobby_door), ("P3", "WARNING", "ACCESS_VIOLATION"))
        self.assertEqual(classify_incident("UNKNOWN", self.server_door), ("P2", "WARNING", "ACCESS_VIOLATION"))
        self.assertEqual(classify_incident("UNAUTHORIZED", self.server_door), ("P1", "CRITICAL", "ACCESS_VIOLATION"))
        self.assertEqual(classify_incident("MANUAL_VERIFY", self.lobby_door), ("P4", "INFO", "ACCESS_VIOLATION"))

    def test_correlation_dedup_and_p3_to_p2_promotion(self) -> None:
        t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
        al1, is_new1, prom1 = create_or_correlate_incident(
            self.db,
            event_code="UNKNOWN",
            alert_type="Người chưa đăng ký",
            description="Lần 1",
            location="Tầng 1",
            door=self.lobby_door,
            now=t0,
        )
        self.assertTrue(is_new1)
        self.assertFalse(prom1)
        self.assertEqual(al1.priority, "P3")
        self.assertEqual(al1.occurrence_count, 1)

        al2, is_new2, prom2 = create_or_correlate_incident(
            self.db,
            event_code="UNKNOWN",
            alert_type="Người chưa đăng ký",
            description="Lần 2",
            location="Tầng 1",
            door=self.lobby_door,
            now=t0 + timedelta(seconds=20),
        )
        self.assertFalse(is_new2)
        self.assertFalse(prom2)
        self.assertEqual(al2.id, al1.id)
        self.assertEqual(al2.occurrence_count, 2)
        self.assertEqual(al2.priority, "P3")

        al3, is_new3, prom3 = create_or_correlate_incident(
            self.db,
            event_code="UNKNOWN",
            alert_type="Người chưa đăng ký",
            description="Lần 3",
            location="Tầng 1",
            door=self.lobby_door,
            now=t0 + timedelta(seconds=45),
        )
        self.assertFalse(is_new3)
        self.assertTrue(prom3)
        self.assertEqual(al3.id, al1.id)
        self.assertEqual(al3.occurrence_count, 3)
        self.assertEqual(al3.priority, "P2")

        self.assertEqual(self.db.query(Alert).count(), 1)
        events = [t.event_type for t in self.db.query(AlertTimeline).filter(AlertTimeline.alert_id == al1.id).order_by(AlertTimeline.created_at.asc()).all()]
        self.assertEqual(events, ["CREATED", "DEDUP_HIT", "PROMOTED"])

    def test_sla_l1_and_l2_auto_escalation(self) -> None:
        t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
        alert, _, _ = create_or_correlate_incident(
            self.db,
            event_code="FORCED_ENTRY",
            alert_type="Cạy cửa trái phép",
            description="Phát hiện mở cửa trái phép",
            location="Phòng Server B",
            door=self.server_door,
            now=t0,
            dedup_window_seconds=0,
        )
        self.assertEqual(alert.priority, "P1")

        # 25s (< 30s ACK SLA): no escalation
        res_early = process_sla_escalations(self.db, now=t0 + timedelta(seconds=25))
        self.assertEqual(len(res_early), 0)
        self.assertEqual(alert.escalation_level, 0)

        # 31s (> 30s ACK SLA): L1 escalation
        res_l1 = process_sla_escalations(self.db, now=t0 + timedelta(seconds=31))
        self.assertEqual(len(res_l1), 1)
        self.db.refresh(alert)
        self.assertEqual(alert.escalation_level, 1)
        self.assertEqual(alert.status, "ESCALATED")

        # 301s (> 300s Resolve SLA): L2 escalation
        res_l2 = process_sla_escalations(self.db, now=t0 + timedelta(seconds=301))
        self.assertEqual(len(res_l2), 1)
        self.db.refresh(alert)
        self.assertEqual(alert.escalation_level, 2)

        notifs = self.db.query(Notification).all()
        self.assertGreaterEqual(len(notifs), 3)

    def test_mandatory_resolution_note_assign_notes_and_ack_all_skip_p1_p2(self) -> None:
        t0 = datetime.now(timezone.utc) - timedelta(seconds=20)
        p1, _, _ = create_or_correlate_incident(
            self.db, event_code="SPOOF_ATTEMPT", alert_type="Giả mạo P1", description="Spoof", location="Lobby", door=self.lobby_door, now=t0, dedup_window_seconds=0
        )
        p2, _, _ = create_or_correlate_incident(
            self.db, event_code="DOOR_HELD_OPEN", alert_type="Giữ cửa P2", description="Held", location="Lobby", door=self.lobby_door, now=t0, dedup_window_seconds=0
        )
        p3, _, _ = create_or_correlate_incident(
            self.db, event_code="UNKNOWN", alert_type="Người lạ P3", description="Unknown", location="Lobby", door=self.lobby_door, now=t0, dedup_window_seconds=0
        )
        p4, _, _ = create_or_correlate_incident(
            self.db, event_code="MANUAL_VERIFY", alert_type="Cận ngưỡng P4", description="Low conf", location="Lobby", door=self.lobby_door, now=t0, dedup_window_seconds=0
        )

        # acknowledge-all must ONLY acknowledge P3 & P4 and skip P1 & P2
        with patch.object(alerts_api.ws_manager, "broadcast", new_callable=AsyncMock):
            ack_all = self.client.put("/api/v1/alerts/acknowledge-all")
        self.assertEqual(ack_all.status_code, 200)
        self.assertEqual(ack_all.json()["acknowledged_count"], 2)
        self.assertEqual(ack_all.json()["skipped_high_priority_count"], 2)

        self.db.refresh(p1)
        self.db.refresh(p2)
        self.db.refresh(p3)
        self.db.refresh(p4)
        self.assertEqual(p1.status, "UNRESOLVED")
        self.assertEqual(p2.status, "UNRESOLVED")
        self.assertEqual(p3.status, "INVESTIGATING")
        self.assertEqual(p4.status, "INVESTIGATING")

        # P1 resolve without note -> 400
        with patch.object(alerts_api.ws_manager, "broadcast", new_callable=AsyncMock):
            bad_res = self.client.put(f"/api/v1/alerts/{p1.id}/resolve", json={"notes": "ok"})
            self.assertEqual(bad_res.status_code, 400)

            # Assign to security_user
            assign_res = self.client.put(f"/api/v1/alerts/{p1.id}/assign", json={"assigned_to_id": self.security_user.id})
            self.assertEqual(assign_res.status_code, 200)
            self.assertEqual(assign_res.json()["assigned_to"], "Bảo vệ Ca 1")
            self.assertIsNotNone(assign_res.json()["mtta_seconds"])

            # Add investigation note
            note_res = self.client.post(f"/api/v1/alerts/{p1.id}/notes", json={"note": "Đang kiểm tra camera góc rộng"})
            self.assertEqual(note_res.status_code, 200)

            # Resolve P1 as FALSE_POSITIVE with full note
            ok_res = self.client.put(
                f"/api/v1/alerts/{p1.id}/resolve",
                json={"resolution_code": "FALSE_POSITIVE", "notes": "Ánh sáng chói gây nhầm liveness"},
            )
            self.assertEqual(ok_res.status_code, 200)
            self.assertEqual(ok_res.json()["status"], "FALSE_POSITIVE")
            self.assertIsNotNone(ok_res.json()["mttr_seconds"])

        # Detail endpoint includes timelines and playbook_steps
        detail = self.client.get(f"/api/v1/alerts/{p1.id}")
        self.assertEqual(detail.status_code, 200)
        detail_json = detail.json()
        self.assertGreaterEqual(len(detail_json["timelines"]), 4)
        self.assertGreaterEqual(len(detail_json["playbook_steps"]), 1)

        # Metrics endpoint
        metrics = self.client.get("/api/v1/alerts/sla-metrics?time_range=all")
        self.assertEqual(metrics.status_code, 200)
        self.assertEqual(metrics.json()["total_alerts"], 4)
        self.assertEqual(metrics.json()["resolved_alerts"], 1)

    def test_policies_admin_rbac_and_watchdog_ai_down(self) -> None:
        # SECURITY can list policies but cannot update
        self.current_test_user = self.security_user
        pol_list = self.client.get("/api/v1/alerts/policies")
        self.assertEqual(pol_list.status_code, 200)
        self.assertEqual(len(pol_list.json()), 4)

        forbidden = self.client.put("/api/v1/alerts/policies/P1", json={"ack_sla_seconds": 20})
        self.assertEqual(forbidden.status_code, 403)

        # ADMIN can update policy
        self.current_test_user = self.admin_user
        updated = self.client.put("/api/v1/alerts/policies/P1", json={"ack_sla_seconds": 25})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["ack_sla_seconds"], 25)

        # Watchdog creates P2 AI_SERVICE_DOWN after 2 consecutive failures
        wd = AlertWatchdog()
        with (
            patch("app.services.alert_watchdog.SessionLocal", self.SessionLocal),
            patch("app.services.alert_watchdog.ai_client.check_health", new_callable=AsyncMock, return_value={"status": "unreachable"}),
        ):
            asyncio.run(wd.run_once())
            self.assertEqual(self.db.query(Alert).count(), 0)
            asyncio.run(wd.run_once())
            self.assertEqual(self.db.query(Alert).count(), 1)
            ai_alert = self.db.query(Alert).first()
            self.assertEqual(ai_alert.priority, "P2")
            self.assertEqual(ai_alert.category, "SYSTEM_AI")


if __name__ == "__main__":
    unittest.main(verbosity=2)
