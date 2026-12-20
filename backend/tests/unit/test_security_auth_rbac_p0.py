"""
Automated P0/P1 Security, Auth, RBAC, IDOR, Biometric Bypass, CSV Injection & Internal Key Tests.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT_DIR = Path(__file__).resolve().parents[3]
BACKEND_DIR = ROOT_DIR / "backend"
AI_DIR = ROOT_DIR / "ai-service"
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

from app.api.v1.auth import _LOGIN_ATTEMPTS  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.security import (  # noqa: E402
    _REVOKED_JTIS,
    _USER_REVOKED_AFTER,
    get_password_hash,
)
from app.core.utils import validate_safe_remote_url  # noqa: E402
from app.database.session import Base, get_db  # noqa: E402
from app.main import app as backend_app  # noqa: E402
from app.models.camera import Camera  # noqa: E402
from app.models.door import Door  # noqa: E402
from app.models.face import FaceProfile  # noqa: E402
from app.models.notification import Notification  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.alert_engine import (  # noqa: E402
    ensure_default_policies,
    ensure_phase2_alert_schema,
    ensure_phase4_enterprise_schema,
)


class SecurityAuthRbacP0Tests(unittest.TestCase):
    def setUp(self) -> None:
        _LOGIN_ATTEMPTS.clear()
        _REVOKED_JTIS.clear()
        _USER_REVOKED_AFTER.clear()

        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        ensure_phase2_alert_schema(self.engine)
        ensure_phase4_enterprise_schema(self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db = self.SessionLocal()
        ensure_default_policies(self.db)

        pw_hash = get_password_hash("Pass@1234")
        self.admin_user = User(
            id="sec-admin-1",
            employee_id="EMP-0001",
            email="admin@facegate.ai",
            full_name="Admin User",
            department="IT Security",
            role="ADMIN",
            is_superuser=True,
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.sec_user = User(
            id="sec-guard-1",
            employee_id="EMP-0002",
            email="guard@facegate.ai",
            full_name="Guard Operator",
            department="Security",
            role="SECURITY",
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.staff_a = User(
            id="sec-staff-1",
            employee_id="EMP-0003",
            email="staffa@facegate.ai",
            full_name="Nhan Vien A",
            department="Engineering",
            role="STAFF",
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.staff_b = User(
            id="sec-staff-2",
            employee_id="EMP-0004",
            email="staffb@facegate.ai",
            full_name="Nhan Vien B",
            department="HR",
            role="STAFF",
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.locked_user = User(
            id="sec-locked-1",
            employee_id="EMP-0005",
            email="locked@facegate.ai",
            full_name="Locked User",
            department="HR",
            role="STAFF",
            status="LOCKED",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.door_1 = Door(
            id="door-sec-1",
            door_code="D-SEC-1",
            name="Cửa Chính Test",
            location="Lobby",
            door_type="entrance",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        self.cam_1 = Camera(
            id="cam-sec-1",
            camera_code="CAM-SEC-1",
            name="Cam Test",
            location="Lobby",
            rtsp_url="rtsp://admin:supersecret@192.168.1.50:554/stream1",
            ip_address="192.168.1.50",
            port=554,
            status="Online",
            door_id=self.door_1.id,
            is_deleted=False,
        )
        self.face_a = FaceProfile(
            id="fp-staff-a",
            user_id=self.staff_a.id,
            employee_id=self.staff_a.employee_id,
            status="ACTIVE",
            quality_score=0.98,
            samples_count=5,
        )
        self.face_a.set_encoding_vector([0.1] * 128)
        self.face_a.encoding = None

        self.face_b = FaceProfile(
            id="fp-staff-b",
            user_id=self.staff_b.id,
            employee_id=self.staff_b.employee_id,
            status="ACTIVE",
            quality_score=0.98,
            samples_count=5,
        )
        self.face_b.set_encoding_vector([0.2] * 128)
        self.face_b.encoding = None

        self.db.add_all([
            self.admin_user,
            self.sec_user,
            self.staff_a,
            self.staff_b,
            self.locked_user,
            self.door_1,
            self.cam_1,
            self.face_a,
            self.face_b,
        ])
        self.db.commit()

        def _override_get_db():
            yield self.db

        self._prev_overrides = dict(backend_app.dependency_overrides)
        backend_app.dependency_overrides[get_db] = _override_get_db
        self.client = TestClient(backend_app)

    def tearDown(self) -> None:
        backend_app.dependency_overrides.clear()
        backend_app.dependency_overrides.update(self._prev_overrides)
        self.db.close()

    def _login(self, identifier: str, password: str = "Pass@1234") -> str:
        res = self.client.post("/api/v1/auth/login", json={"username_or_email": identifier, "password": password})
        self.assertEqual(res.status_code, 200, res.text)
        # Clear cookie jar so subsequent unauthenticated/Bearer tests stay isolated per actor
        self.client.cookies.clear()
        return res.json()["access_token"]

    def test_login_hardening_rate_limit_and_token_revocation(self) -> None:
        # 1. Non-unique full_name login must fail
        r_name = self.client.post("/api/v1/auth/login", json={"username_or_email": "Nhan Vien A", "password": "Pass@1234"})
        self.assertEqual(r_name.status_code, 401)

        # 2. Locked account rejected
        r_lock = self.client.post("/api/v1/auth/login", json={"username_or_email": "locked@facegate.ai", "password": "Pass@1234"})
        self.assertEqual(r_lock.status_code, 403)

        # 3. Valid login -> logout revokes token immediately
        token = self._login("staffa@facegate.ai")
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=headers).status_code, 200)
        self.assertEqual(self.client.post("/api/v1/auth/logout", headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=headers).status_code, 401)

        # 4. Brute-force rate limiting triggers HTTP 429 after 10 failures
        _LOGIN_ATTEMPTS.clear()
        for _ in range(10):
            r_bad = self.client.post("/api/v1/auth/login", json={"username_or_email": "EMP-0003", "password": "WrongPassword!"})
            self.assertEqual(r_bad.status_code, 401)
        r_limited = self.client.post("/api/v1/auth/login", json={"username_or_email": "EMP-0003", "password": "Pass@1234"})
        self.assertEqual(r_limited.status_code, 429)

    def test_admin_lock_revokes_existing_user_session(self) -> None:
        staff_token = self._login("EMP-0003")
        admin_token = self._login("EMP-0001")
        self.assertEqual(
            self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token}"}).status_code,
            200,
        )
        lock_res = self.client.put(
            f"/api/v1/users/{self.staff_a.id}/status",
            json={"status": "LOCKED"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        self.assertEqual(lock_res.status_code, 200)
        # Revoked session rejected
        after_res = self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token}"})
        self.assertIn(after_res.status_code, (401, 403))

    def test_rbac_idor_rtsp_masking_and_upload_protection(self) -> None:
        staff_token = self._login("EMP-0003")
        guard_token = self._login("EMP-0002")
        admin_token = self._login("EMP-0001")
        h_staff = {"Authorization": f"Bearer {staff_token}"}
        h_guard = {"Authorization": f"Bearer {guard_token}"}
        h_admin = {"Authorization": f"Bearer {admin_token}"}

        # Unauthenticated checks
        self.assertEqual(self.client.get("/api/v1/users").status_code, 401)
        self.assertEqual(self.client.get("/metrics").status_code, 401)
        self.assertEqual(self.client.get("/uploads/snapshots/test.jpg").status_code, 401)

        # STAFF denied admin/security/IDOR endpoints
        self.assertEqual(self.client.get("/api/v1/users", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.get(f"/api/v1/users/{self.staff_b.id}", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.get(f"/api/v1/users/{self.staff_b.id}/access-history", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/faces", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.get(f"/api/v1/faces/{self.staff_b.employee_id}", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.get(f"/api/v1/faces/pre-check?employee_id={self.staff_b.employee_id}", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.post(f"/api/v1/cameras/{self.cam_1.id}/test", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/roles", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/settings", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/doors", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.get("/metrics", headers=h_staff).status_code, 403)

        # STAFF can access own profile/face metadata with encoding_vector masked
        own_user = self.client.get(f"/api/v1/users/{self.staff_a.id}", headers=h_staff)
        self.assertEqual(own_user.status_code, 200)
        own_face = self.client.get(f"/api/v1/faces/{self.staff_a.employee_id}", headers=h_staff)
        self.assertEqual(own_face.status_code, 200)
        self.assertIsNone(own_face.json()["encoding_vector"])

        # SECURITY sees masked RTSP credentials, ADMIN sees unmasked
        cams_guard = self.client.get("/api/v1/cameras", headers=h_guard)
        self.assertEqual(cams_guard.status_code, 200)
        self.assertNotIn("supersecret", cams_guard.json()[0]["rtsp_url"])
        cams_admin = self.client.get("/api/v1/cameras", headers=h_admin)
        self.assertEqual(cams_admin.status_code, 200)
        self.assertIn("supersecret", cams_admin.json()[0]["rtsp_url"])

        # Notifications IDOR
        n_other = Notification(id="notif-b-1", title="Test", message="Private", type="info", user_id=self.staff_b.id)
        self.db.add(n_other)
        self.db.commit()
        self.assertEqual(self.client.post("/api/v1/notifications/notif-b-1/read", headers=h_staff).status_code, 403)
        self.assertEqual(self.client.delete("/api/v1/notifications/notif-b-1", headers=h_staff).status_code, 403)
        self.assertEqual(
            self.client.post(
                "/api/v1/notifications",
                json={"title": "Spam", "message": "Hello", "user_id": self.staff_b.id},
                headers=h_staff,
            ).status_code,
            403,
        )

    def test_biometric_bypass_blocked_invalid_door_404_ssrf_and_csv_sanitization(self) -> None:
        staff_token = self._login("EMP-0003")
        admin_token = self._login("EMP-0001")
        h_staff = {"Authorization": f"Bearer {staff_token}"}
        h_admin = {"Authorization": f"Bearer {admin_token}"}

        # 1. STAFF attempting direct employee_id + simulated_confidence spoof without face_vector -> must NOT grant!
        spoof_res = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "employee_id": self.admin_user.employee_id,
                "simulated_confidence": 99.9,
                "door_id": self.door_1.id,
            },
            headers=h_staff,
        )
        self.assertEqual(spoof_res.status_code, 200, spoof_res.text)
        self.assertNotEqual(spoof_res.json()["result"], "GRANTED")
        self.assertFalse(spoof_res.json()["door_unlocked"])

        # 2. Explicit non-existent door_id -> 404 (no silent fallback)
        bad_door = self.client.post(
            "/api/v1/recognition/verify",
            json={"door_id": "nonexistent-door-999", "face_vector": [0.1] * 128},
            headers=h_admin,
        )
        self.assertEqual(bad_door.status_code, 404)

        # 3. SSRF remote URL validator rejects loopback and private IPs
        for bad_url in ("http://127.0.0.1/secret", "http://169.254.169.254/latest", "http://localhost:8000/test", "file:///etc/passwd"):
            with self.assertRaises(ValueError):
                validate_safe_remote_url(bad_url)

        # 4. CSV Injection sanitization + malformed date HTTP 400
        self.db.add(
            AccessLog(
                id="csv-inj-1",
                log_number=999,
                timestamp=datetime.now(timezone.utc),
                employee_id="=CMD()",
                user_name="+HYPERLINK()",
                department="-2+3",
                door_id=self.door_1.id,
                door_name="@SUM(A1:A2)",
                result="DENIED",
                confidence=10.0,
            )
        )
        self.db.commit()

        csv_res = self.client.get("/api/v1/access-logs/export", headers=h_admin)
        self.assertEqual(csv_res.status_code, 200)
        body_txt = csv_res.content.decode("utf-8-sig")
        self.assertIn("'=CMD()", body_txt)
        self.assertIn("'+HYPERLINK()", body_txt)
        self.assertIn("'-2+3", body_txt)
        self.assertIn("'@SUM(A1:A2)", body_txt)

        bad_date = self.client.get("/api/v1/access-logs?date_from=not-a-date", headers=h_admin)
        self.assertEqual(bad_date.status_code, 400)

    def test_waiting_self_onboarding_and_change_password(self) -> None:
        pw_hash = get_password_hash("Temp@1234")
        waiting_user = User(
            id="sec-wait-1",
            employee_id="EMP-0099",
            email="waiting@company.com.vn",
            full_name="Nhan Vien Cho Face",
            department="IT",
            role="STAFF",
            status="WAITING",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.db.add(waiting_user)
        self.db.commit()

        # 1. WAITING user can log in to web portal
        login_res = self.client.post(
            "/api/v1/auth/login",
            json={"username_or_email": "waiting@company.com.vn", "password": "Temp@1234"},
        )
        self.assertEqual(login_res.status_code, 200, login_res.text)
        body = login_res.json()
        self.assertEqual(body["user"]["status"], "WAITING")
        self.assertFalse(body["user"]["has_face_registration"])
        h_wait = {"Authorization": f"Bearer {body['access_token']}"}
        self.client.cookies.clear()

        # 2. WAITING user can view /auth/me, own pre-check, and change password,
        #    but is blocked from recognition/admin/other-employee endpoints
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=h_wait).status_code, 200)
        self.assertEqual(
            self.client.get("/api/v1/faces/pre-check?employee_id=EMP-0099", headers=h_wait).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/recognition/verify",
                json={"door_id": self.door_1.id, "face_vector": [0.1] * 128},
                headers=h_wait,
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get("/api/v1/users", headers=h_wait).status_code, 403)

        # 3. Change password works and old password stops working
        bad_cp = self.client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "Wrong@123", "new_password": "NewPass@99"},
            headers=h_wait,
        )
        self.assertEqual(bad_cp.status_code, 400)
        ok_cp = self.client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "Temp@1234", "new_password": "NewPass@99"},
            headers=h_wait,
        )
        self.assertEqual(ok_cp.status_code, 200, ok_cp.text)
        self.assertEqual(
            self.client.post(
                "/api/v1/auth/login",
                json={"username_or_email": "waiting@company.com.vn", "password": "Temp@1234"},
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/auth/login",
                json={"username_or_email": "waiting@company.com.vn", "password": "NewPass@99"},
            ).status_code,
            200,
        )

        # 4. Self-enrolling face transitions WAITING -> ACTIVE (non-overlapping orthogonal vector)
        ortho_vec = [0.0] * 128
        ortho_vec[127] = 1.0
        enroll_res = self.client.post(
            "/api/v1/faces/enroll",
            json={
                "employee_id": "EMP-0099",
                "encoding_vector": ortho_vec,
                "vector_algo": "geom_v2_128d",
                "quality_score": 0.95,
            },
            headers=h_wait,
        )
        self.assertEqual(enroll_res.status_code, 200, enroll_res.text)
        me_after = self.client.get("/api/v1/auth/me", headers=h_wait)
        self.assertEqual(me_after.status_code, 200)
        self.assertEqual(me_after.json()["status"], "ACTIVE")
        self.assertTrue(me_after.json()["has_face_registration"])


if __name__ == "__main__":
    unittest.main()
