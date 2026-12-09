"""
Phase 3 Automated Tests:
- Standalone Device Service endpoints (/health, /unlock, /lock, /emergency/*, /sensors/event)
- Backend /doors/hardware-health & /doors/{id}/hardware-event -> P1 FORCED_OPEN_ALARM
- VirtualDoorManager automatic Held-Open monitor -> P2 DOOR_HELD_OPEN
- RTSP TCP probe & AlertWatchdog Camera Offline P2 detection
- AI Service Face Quality Gate & Liveness checks + Backend gray-zone MANUAL_VERIFY safety
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT_DIR = Path(__file__).resolve().parents[3]
BACKEND_DIR = ROOT_DIR / "backend"
DEVICE_DIR = ROOT_DIR / "device-service"
AI_DIR = ROOT_DIR / "ai-service"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.models.access_log import AccessLog  # noqa: E402
from app.models.face import FaceProfile, Vector  # noqa: E402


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
from app.main import app as backend_app  # noqa: E402
from app.models.alert import Alert  # noqa: E402
from app.models.camera import Camera  # noqa: E402
from app.models.door import Door  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.alert_engine import ensure_default_policies, ensure_phase2_alert_schema  # noqa: E402
from app.services.alert_watchdog import AlertWatchdog  # noqa: E402
from app.services.rtsp_worker import probe_camera_connectivity  # noqa: E402
from app.services.virtual_door_service import VirtualDoorManager, VirtualDoorState  # noqa: E402
from app.api.v1 import recognition as recognition_api  # noqa: E402


def _load_module_isolated(app_dir: Path, mod_rel: str, name: str):
    """Load a module from device-service or ai-service without colliding with backend `app`."""
    saved_app_mods = {k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")}
    for k in list(saved_app_mods.keys()):
        sys.modules.pop(k, None)
    sys.path.insert(0, str(app_dir))
    try:
        spec = importlib.util.spec_from_file_location(name, str(app_dir / mod_rel))
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        if str(app_dir) in sys.path:
            sys.path.remove(str(app_dir))
        for k in list(sys.modules.keys()):
            if k == "app" or k.startswith("app."):
                sys.modules.pop(k, None)
        sys.modules.update(saved_app_mods)


class Phase3HardwareRtspAiTests(unittest.TestCase):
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
            full_name="Admin Phase3",
            role="ADMIN",
            status="ACTIVE",
            is_deleted=False,
        )
        self.door = Door(
            id="door-1",
            door_code="DOOR-01",
            name="Cửa chính Lobby",
            location="Tầng 1",
            door_type="entrance",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        self.face_vec = [0.25] * 128
        self.face_profile = FaceProfile(
            id="fp-1",
            user_id="user-admin-1",
            employee_id="EMP-0001",
            encoding=None,
            face_encoding_json=self.face_vec,
            status="ACTIVE",
            samples_count=5,
        )
        self.rtsp_cam = Camera(
            id="cam-rtsp-1",
            camera_code="CAM-RTSP-01",
            name="Camera Cổng RTSP",
            location="Cổng chính",
            door_id="door-1",
            rtsp_url="rtsp://127.0.0.1:59999/live",
            ip_address="127.0.0.1",
            port=59999,
            status="Online",
            is_deleted=False,
        )
        self.db.add_all([self.admin_user, self.door, self.face_profile, self.rtsp_cam])
        self.db.commit()

        def _override_get_db():
            session = self.SessionLocal()
            try:
                yield session
            finally:
                session.close()

        backend_app.dependency_overrides[get_db] = _override_get_db
        backend_app.dependency_overrides[get_current_user] = lambda: self.admin_user
        backend_app.dependency_overrides[get_current_user_or_service] = lambda: self.admin_user

        recognition_api.alert_throttler.reset()
        recognition_api.alert_throttler._redis_retry_after = float("inf")
        self.client = TestClient(backend_app)

    def tearDown(self) -> None:
        backend_app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def test_device_service_endpoints_and_sensor_event(self) -> None:
        dev_main = _load_module_isolated(DEVICE_DIR, "app/main.py", "device_service_main")
        dev_client = TestClient(dev_main.app)

        h = dev_client.get("/health")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.json()["mode"], "SIMULATION")
        self.assertTrue(h.json()["fail_safe"])

        # Missing/wrong internal key must be rejected with 403
        unauth_u = dev_client.post("/doors/door-1/unlock", json={"door_name": "Cửa chính", "duration": 1})
        self.assertEqual(unauth_u.status_code, 403)

        svc_headers = {"X-Internal-Service-Key": dev_main.device_settings.INTERNAL_SERVICE_KEY}

        u = dev_client.post("/doors/door-1/unlock", json={"door_name": "Cửa chính", "duration": 1, "auto_relock": False}, headers=svc_headers)
        self.assertEqual(u.status_code, 200)
        self.assertEqual(u.json()["telemetry"]["relay_state"], "UNLOCKED")

        lk = dev_client.post("/doors/door-1/lock", json={"door_name": "Cửa chính", "duration": 0}, headers=svc_headers)
        self.assertEqual(lk.status_code, 200)
        self.assertEqual(lk.json()["telemetry"]["relay_state"], "LOCKED")

        ev = dev_client.post("/doors/emergency/evacuate", json={"door_ids": ["door-1"]}, headers=svc_headers)
        self.assertEqual(ev.status_code, 200)
        self.assertEqual(ev.json()["affected_doors"], 1)

        with patch.object(dev_main.httpx.AsyncClient, "post", new_callable=AsyncMock) as mock_post:
            mock_post.return_value.status_code = 200
            sens = dev_client.post("/sensors/event", json={"door_id": "door-1", "event": "OPEN"}, headers=svc_headers)
            self.assertEqual(sens.status_code, 200)
            self.assertEqual(sens.json()["telemetry"]["contact_sensor"], "OPEN")
            self.assertTrue(sens.json()["forwarded_to_backend"])

    def test_backend_hardware_health_and_forced_entry_p1_alert(self) -> None:
        hw = self.client.get("/api/v1/doors/hardware-health")
        self.assertEqual(hw.status_code, 200)
        self.assertIn("connected", hw.json())
        self.assertIn("mode", hw.json())

        # Physical OPEN while door is LOCKED -> FORCED_OPEN_ALARM + P1 Alert
        with patch("app.database.session.SessionLocal", self.SessionLocal):
            res = self.client.post("/api/v1/doors/door-1/hardware-event", json={"event": "OPEN"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["state"], VirtualDoorState.FORCED_OPEN_ALARM.value)
        alert = self.db.query(Alert).first()
        self.assertIsNotNone(alert)
        self.assertEqual(alert.priority, "P1")
        self.assertEqual(alert.severity, "CRITICAL")

    def test_virtual_door_auto_held_open_monitor(self) -> None:
        vdm = VirtualDoorManager()

        async def _run() -> None:
            with (
                patch("app.database.session.SessionLocal", self.SessionLocal),
                patch("app.services.virtual_door_service.device_client.unlock_door", new_callable=AsyncMock, return_value=None),
            ):
                await vdm.unlock("door-1", door_name="Cửa chính Lobby", duration=5)
                d = vdm._ensure_door_init("door-1", "Cửa chính Lobby")
                d["state"] = VirtualDoorState.OPEN.value
                d["contact_sensor"] = "OPEN"
                await vdm._start_held_open_monitor("door-1", threshold_seconds=1)
                await asyncio.sleep(1.25)

        asyncio.run(_run())
        state = vdm.get_state("door-1")
        self.assertEqual(state["state"], VirtualDoorState.HELD_OPEN_WARNING.value)
        alert = self.db.query(Alert).filter(Alert.category == "PHYSICAL_SECURITY").first()
        self.assertIsNotNone(alert)
        self.assertEqual(alert.priority, "P2")

    def test_rtsp_probe_and_watchdog_camera_offline_p2(self) -> None:
        # 1. Start temporary local TCP listener to test reachable probe
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def _accept_once():
            try:
                conn, _ = srv.accept()
                conn.close()
            except Exception:
                pass

        t = threading.Thread(target=_accept_once, daemon=True)
        t.start()
        ok, latency, _ = probe_camera_connectivity(f"rtsp://127.0.0.1:{port}/live", timeout=1.0)
        srv.close()
        self.assertTrue(ok)
        self.assertGreaterEqual(latency, 1)

        # 2. Watchdog detects unreachable RTSP camera after 2 consecutive ticks -> P2 CAMERA_OFFLINE
        wd = AlertWatchdog()
        with (
            patch("app.services.alert_watchdog.SessionLocal", self.SessionLocal),
            patch("app.services.alert_watchdog.ai_client.check_health", new_callable=AsyncMock, return_value={"status": "healthy"}),
            patch("app.services.alert_watchdog.device_client.check_health", new_callable=AsyncMock, return_value={"status": "unreachable"}),
        ):
            asyncio.run(wd.run_once())
            self.db.refresh(self.rtsp_cam)
            self.assertEqual(self.rtsp_cam.status, "Online")

            asyncio.run(wd.run_once())
            self.db.refresh(self.rtsp_cam)
            self.assertEqual(self.rtsp_cam.status, "Offline")

        cam_alert = self.db.query(Alert).filter(Alert.category == "DEVICE_HEALTH").first()
        self.assertIsNotNone(cam_alert)
        self.assertEqual(cam_alert.priority, "P2")

        streams = self.client.get("/api/v1/cameras/streams/status")
        self.assertEqual(streams.status_code, 200)
        self.assertIn("streams", streams.json())

    def test_ai_quality_gate_and_backend_gray_zone_safety(self) -> None:
        liveness_mod = _load_module_isolated(AI_DIR, "app/services/liveness_service.py", "ai_liveness_mod")
        ls = liveness_mod.LivenessService()
        ls.load_models("nonexistent-dir")

        # Small & dark face -> quality issues detected
        dark_small = np.zeros((100, 100, 3), dtype=np.uint8)
        q_score, issues = ls.check_face_quality(dark_small, bbox=[10, 10, 40, 40], kps=[[15, 20], [35, 20], [34, 28]])
        self.assertLess(q_score, 0.5)
        self.assertIn("FACE_TOO_SMALL", issues)
        self.assertIn("TOO_DARK", issues)

        # Backend recognition gray-zone (low quality_score) refuses unlock safely
        with patch.object(recognition_api.ws_manager, "broadcast", new_callable=AsyncMock):
            res = self.client.post(
                "/api/v1/recognition/verify",
                json={
                    "door_id": "door-1",
                    "camera_id": "cam-rtsp-1",
                    "face_vector": self.face_vec,
                    "liveness_passed": True,
                    "liveness_score": 0.92,
                    "quality_score": 0.35,
                    "quality_issues": ["TOO_DARK", "TOO_BLURRY"],
                    "multi_frame_count": 3,
                },
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["result"], "MANUAL_VERIFY")
        self.assertFalse(res.json()["door_unlocked"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
