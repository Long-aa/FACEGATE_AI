"""
Phase 1 Automated Tests: Alert APIs, Snapshot Evidence, Redis/Memory Throttling,
Recognition Multi-Face Alerts, WebSocket Fallback, and Virtual Door Alert Safety.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image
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


# SQLite does not support PostgreSQL Sequence server_default on non-PK columns
AccessLog.__table__.c.log_number.server_default = None
AccessLog.__table__.c.log_number.default = None


from app.core.security import get_current_user, get_current_user_or_service  # noqa: E402
from app.database.session import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.alert import Alert  # noqa: E402
from app.models.audit import AuditLog  # noqa: E402
from app.models.camera import Camera  # noqa: E402
from app.models.door import Door  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.alert_throttler import AlertThrottler  # noqa: E402
from app.services.snapshot_service import UPLOADS_DIR, save_alert_snapshot  # noqa: E402
from app.services.virtual_door_service import VirtualDoorManager, VirtualDoorState  # noqa: E402
from app.websocket.manager import ConnectionManager  # noqa: E402
from app.api.v1 import alerts as alerts_api  # noqa: E402
from app.api.v1 import recognition as recognition_api  # noqa: E402


def _make_test_image_base64() -> str:
    img = Image.new("RGB", (120, 90), color=(20, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("utf-8")


class Phase1AlertsAndRealtimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

        self.db = self.SessionLocal()
        self.admin_user = User(
            id="user-admin-1",
            employee_id="EMP-0001",
            email="admin@facegate.ai",
            full_name="Admin Test",
            role="ADMIN",
            status="ACTIVE",
            is_deleted=False,
        )
        self.staff_user = User(
            id="user-staff-1",
            employee_id="EMP-0002",
            email="staff@facegate.ai",
            full_name="Staff Test",
            role="STAFF",
            status="ACTIVE",
            is_deleted=False,
        )
        self.door = Door(
            id="door-1",
            door_code="DOOR-01",
            name="Cửa chính Lobby",
            location="Tầng 1 - Sảnh chính",
            door_type="entrance",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        self.camera = Camera(
            id="cam-1",
            camera_code="CAM-01",
            name="Camera Sảnh chính",
            location="Tầng 1 - Sảnh chính",
            door_id="door-1",
            status="Online",
            is_deleted=False,
        )
        self.db.add_all([self.admin_user, self.staff_user, self.door, self.camera])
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
        # Force in-memory throttling during unit tests (no live Redis required)
        recognition_api.alert_throttler._redis_retry_after = float("inf")

        self.created_snapshot_files: list[Path] = []
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()
        for fpath in self.created_snapshot_files:
            try:
                if fpath.exists():
                    fpath.unlink()
            except Exception:
                pass

    def _track_snapshot(self, url: str | None) -> None:
        if url and url.startswith("/uploads/"):
            rel = url.removeprefix("/uploads/")
            self.created_snapshot_files.append(UPLOADS_DIR / rel)

    def test_alert_throttler_memory_and_redis(self) -> None:
        throttler = AlertThrottler(redis_url="redis://127.0.0.1:6399")
        throttler._redis_retry_after = float("inf")
        self.assertTrue(throttler.should_trigger("k1", 5.0))
        self.assertFalse(throttler.should_trigger("k1", 5.0))
        throttler.reset()
        self.assertTrue(throttler.should_trigger("k1", 5.0))

        # Mock healthy Redis client path
        mock_redis = MagicMock()
        mock_redis.set.side_effect = [True, False]
        throttler_redis = AlertThrottler()
        throttler_redis._redis_client = mock_redis
        self.assertTrue(throttler_redis.should_trigger("k2", 10.0))
        self.assertFalse(throttler_redis.should_trigger("k2", 10.0))
        self.assertEqual(mock_redis.set.call_count, 2)

    def test_snapshot_service_valid_and_invalid(self) -> None:
        self.assertIsNone(save_alert_snapshot(None))
        self.assertIsNone(save_alert_snapshot("not-valid-base64"))

        b64 = _make_test_image_base64()
        snap_url = save_alert_snapshot(b64)
        self.assertIsNotNone(snap_url)
        self.assertTrue(snap_url.startswith("/uploads/snapshots/"))
        self._track_snapshot(snap_url)

        # Verify backend StaticFiles serves the saved snapshot
        resp = self.client.get(snap_url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["content-type"], "image/jpeg")

    def test_alerts_time_range_acknowledge_and_resolve_with_note(self) -> None:
        now = datetime.now(timezone.utc)
        a_recent = Alert(
            id="alert-recent",
            alert_type="Người chưa đăng ký",
            description="Recent alert",
            location="Sảnh chính",
            severity="WARNING",
            status="UNRESOLVED",
            snapshot_url="/uploads/snapshots/sample.jpg",
            timestamp=now - timedelta(hours=2),
        )
        a_week = Alert(
            id="alert-week",
            alert_type="Giữ cửa quá lâu",
            description="3 days old",
            location="Cửa phụ",
            severity="INFO",
            status="UNRESOLVED",
            timestamp=now - timedelta(days=3),
        )
        a_old = Alert(
            id="alert-old",
            alert_type="Cảnh báo giả mạo",
            description="20 days old",
            location="Server",
            severity="CRITICAL",
            status="UNRESOLVED",
            timestamp=now - timedelta(days=20),
        )
        self.db.add_all([a_recent, a_week, a_old])
        self.db.commit()

        # Filter 24h -> only recent
        r24 = self.client.get("/api/v1/alerts?time_range=24h")
        self.assertEqual(r24.status_code, 200)
        data24 = r24.json()
        self.assertEqual(data24["total"], 1)
        self.assertEqual(len(data24["items"]), 1)
        self.assertEqual(data24["items"][0]["id"], "alert-recent")
        self.assertEqual(data24["items"][0]["snapshot_url"], "/uploads/snapshots/sample.jpg")

        # Filter 7d -> recent + week
        r7d = self.client.get("/api/v1/alerts?time_range=7d")
        self.assertEqual(r7d.status_code, 200)
        self.assertEqual(r7d.json()["total"], 2)

        # Filter all -> 3 alerts
        rall = self.client.get("/api/v1/alerts?time_range=all")
        self.assertEqual(rall.status_code, 200)
        self.assertEqual(rall.json()["total"], 3)

        # Acknowledge single alert + broadcast
        with patch.object(alerts_api.ws_manager, "broadcast", new_callable=AsyncMock) as mock_ws:
            ack_res = self.client.put("/api/v1/alerts/alert-recent/acknowledge")
            self.assertEqual(ack_res.status_code, 200)
            self.assertEqual(ack_res.json()["status"], "INVESTIGATING")
            self.assertEqual(ack_res.json()["acknowledged_by"], "Admin Test")
            mock_ws.assert_awaited_once()
            self.assertEqual(mock_ws.await_args.args[0]["type"], "ALERT_UPDATED")

        # Resolve single alert with resolution note
        with patch.object(alerts_api.ws_manager, "broadcast", new_callable=AsyncMock) as mock_ws:
            res_resp = self.client.put(
                "/api/v1/alerts/alert-recent/resolve",
                json={"notes": "Đã kiểm tra thẻ khách vãng lai"},
            )
            self.assertEqual(res_resp.status_code, 200)
            self.assertEqual(res_resp.json()["status"], "RESOLVED")
            mock_ws.assert_awaited_once()

        audit = (
            self.db.query(AuditLog)
            .filter(AuditLog.action == "ALERT_RESOLVE", AuditLog.entity_id == "alert-recent")
            .first()
        )
        self.assertIsNotNone(audit)
        self.assertEqual(audit.details["resolution_note"], "Đã kiểm tra thẻ khách vãng lai")

        # Backward compatibility: resolve without JSON body (used by Dashboard quick button)
        res_no_body = self.client.put("/api/v1/alerts/alert-week/resolve")
        self.assertEqual(res_no_body.status_code, 200)
        self.assertEqual(res_no_body.json()["status"], "RESOLVED")

        # RBAC check: STAFF cannot access /alerts
        self.current_test_user = self.staff_user
        forbidden = self.client.get("/api/v1/alerts")
        self.assertEqual(forbidden.status_code, 403)

    def test_recognition_multi_face_throttled_snapshot_and_ws_broadcast(self) -> None:
        b64 = _make_test_image_base64()
        with (
            patch.object(recognition_api.ai_client, "run_pipeline", new_callable=AsyncMock, return_value=None),
            patch.object(recognition_api.ws_manager, "broadcast", new_callable=AsyncMock) as mock_ws,
        ):
            r1 = self.client.post(
                "/api/v1/recognition/verify",
                json={"door_id": "door-1", "camera_id": "cam-1", "face_count": 2, "image_base64": b64},
            )
            r2 = self.client.post(
                "/api/v1/recognition/verify",
                json={"door_id": "door-1", "camera_id": "cam-1", "face_count": 2, "image_base64": b64},
            )

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["result"], "MULTIPLE_FACES")
        self.assertFalse(r1.json()["door_unlocked"])
        self.assertEqual(r2.status_code, 200)

        alerts_in_db = self.db.query(Alert).all()
        self.assertEqual(len(alerts_in_db), 1)
        self.assertIsNotNone(alerts_in_db[0].snapshot_url)
        self._track_snapshot(alerts_in_db[0].snapshot_url)
        # Only 1 ALERT_NEW broadcast for the first frame
        mock_ws.assert_awaited_once()
        ws_payload = mock_ws.await_args.args[0]
        self.assertEqual(ws_payload["type"], "ALERT_NEW")
        self.assertEqual(ws_payload["data"]["snapshot_url"], alerts_in_db[0].snapshot_url)

    def test_recognition_unknown_creates_snapshot_alert(self) -> None:
        b64 = _make_test_image_base64()
        with (
            patch.object(recognition_api.ai_client, "run_pipeline", new_callable=AsyncMock, return_value=None),
            patch.object(recognition_api.ws_manager, "broadcast", new_callable=AsyncMock) as mock_ws,
        ):
            res = self.client.post(
                "/api/v1/recognition/verify",
                json={
                    "door_id": "door-1",
                    "camera_id": "cam-1",
                    "face_vector": [0.1] * 128,
                    "image_base64": b64,
                },
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["result"], "UNKNOWN")
        self.assertFalse(res.json()["door_unlocked"])
        alert = self.db.query(Alert).first()
        self.assertIsNotNone(alert)
        self.assertIsNotNone(alert.snapshot_url)
        self._track_snapshot(alert.snapshot_url)
        self.assertGreaterEqual(mock_ws.await_count, 2)  # ALERT_NEW + RECOGNITION_EVENT

    def test_virtual_door_sync_alert_no_event_loop_and_ws_fallback(self) -> None:
        vdm = VirtualDoorManager()
        # Calling _create_security_alert from sync context without running event loop must not crash
        with patch("app.database.session.SessionLocal", self.SessionLocal):
            vdm._create_security_alert(
                door_id="door-1",
                door_name="Cửa chính Lobby",
                alert_type="Cạy cửa trái phép",
                description="Test forced entry",
                severity="CRITICAL",
            )
        saved = self.db.query(Alert).first()
        self.assertIsNotNone(saved)
        self.assertEqual(saved.severity, "CRITICAL")
        self.assertEqual(VirtualDoorState.LOCKED.value, "LOCKED")

        # WebSocket ConnectionManager local fallback test
        import asyncio

        cm = ConnectionManager(redis_url="redis://127.0.0.1:6399")
        fake_ws = MagicMock()
        fake_ws.send_json = AsyncMock()
        cm.active_connections.append(fake_ws)
        asyncio.run(cm.broadcast({"type": "PING_TEST", "data": {"ok": True}}))
        fake_ws.send_json.assert_awaited_once_with({"type": "PING_TEST", "data": {"ok": True}})


if __name__ == "__main__":
    unittest.main(verbosity=2)
