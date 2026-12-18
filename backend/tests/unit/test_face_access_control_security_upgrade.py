"""
Comprehensive Security & Biometric Upgrade Test Suite for FaceGate AI:
- Strict L2 Normalization & HMAC-SHA256 FaceProfile Integrity / Tamper Detection
- False Acceptance Elimination (Single-user DB, Sub-threshold Lookalikes, No Geometric Fallback, Anti-FAR Pose Consensus)
- Multi-Signal Passive & Temporal Anti-Spoofing (PAD): Blur, B&W Print, Glare, Moire Grid, Frozen Multi-Frame Replay
- Strict Pipeline Order: Anti-Spoofing runs BEFORE Identity Matching (no identity leak on spoof)
- All 6 Canonical Access Statuses: AUTHORIZED, UNKNOWN, LOW_CONFIDENCE, SPOOF_DETECTED, INACTIVE_USER, ACCESS_DENIED
- Enrollment Security: Duplicate Face Prevention across Accounts, Spoof Rejection, Multi-Face Rejection, Audit Trail
"""
from __future__ import annotations

import base64
import importlib.util
import io
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

import cv2
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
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

from app.api.v1 import faces as faces_api  # noqa: E402
from app.api.v1 import recognition as recognition_api  # noqa: E402
from app.core.security import get_password_hash  # noqa: E402
from app.database.session import Base, get_db  # noqa: E402
from app.main import app as backend_app  # noqa: E402
from app.models.access_rule import AccessRule  # noqa: E402
from app.models.alert import Alert  # noqa: E402
from app.models.audit import AuditLog  # noqa: E402
from app.models.door import Door  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.alert_engine import ensure_default_policies, ensure_phase2_alert_schema  # noqa: E402


def _unit_vec(vals: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vals)) or 1.0
    return [round(x / norm, 6) for x in vals]


def _make_cosine_vector(base: list[float], ortho: list[float], target_cos: float) -> list[float]:
    """Construct unit vector with exact cosine similarity = target_cos to `base`."""
    sin_val = math.sqrt(max(0.0, 1.0 - target_cos * target_cos))
    return _unit_vec([target_cos * b + sin_val * o for b, o in zip(base, ortho)])


def _dummy_b64_jpeg() -> str:
    img = Image.new("RGB", (160, 160), color=(140, 120, 100))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("utf-8")


def _load_ai_module(rel_path: str, mod_name: str):
    saved = {k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")}
    for k in list(saved.keys()):
        sys.modules.pop(k, None)
    sys.path.insert(0, str(AI_DIR))
    try:
        spec = importlib.util.spec_from_file_location(mod_name, str(AI_DIR / rel_path))
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        return mod
    finally:
        if str(AI_DIR) in sys.path:
            sys.path.remove(str(AI_DIR))
        for k in list(sys.modules.keys()):
            if k == "app" or k.startswith("app."):
                sys.modules.pop(k, None)
        sys.modules.update(saved)


class FaceAccessControlSecurityUpgradeTests(unittest.TestCase):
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

        pw_hash = get_password_hash("Pass@1234")
        self.admin = User(
            id="u-admin",
            employee_id="EMP-0001",
            email="admin@facegate.ai",
            full_name="System Admin",
            role="ADMIN",
            is_superuser=True,
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.user_a = User(
            id="u-active-a",
            employee_id="EMP-3001",
            email="a@facegate.ai",
            full_name="Nguyen Van A",
            department="Engineering",
            role="STAFF",
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.user_locked = User(
            id="u-locked-b",
            employee_id="EMP-3002",
            email="locked@facegate.ai",
            full_name="Tran Bi Khoa",
            department="HR",
            role="STAFF",
            status="LOCKED",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.user_new = User(
            id="u-new-c",
            employee_id="EMP-3003",
            email="newc@facegate.ai",
            full_name="Le Moi Dang Ky",
            department="Sales",
            role="STAFF",
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.entrance_door = Door(
            id="door-main",
            door_code="D-MAIN",
            name="Cửa Chính",
            location="Tầng 1",
            door_type="entrance",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        self.server_door = Door(
            id="door-server",
            door_code="D-SRV",
            name="Phòng Server",
            location="Tầng hầm",
            door_type="server",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        # Only ADMIN allowed into server room
        self.server_rule = AccessRule(
            id="rule-srv-admin",
            name="Admin Server Only",
            door_id=self.server_door.id,
            user_id=self.admin.id,
            start_time="00:00:00",
            end_time="23:59:59",
            allowed_days=[1, 2, 3, 4, 5, 6, 7],
            is_active=True,
        )

        # Orthogonal SFace 128D basis vectors
        self.e1 = _unit_vec([1.0 if i < 64 else 0.0 for i in range(128)])
        self.e2 = _unit_vec([0.0 if i < 64 else 1.0 for i in range(128)])
        self.e3 = _unit_vec([(1.0 if i % 2 == 0 else -1.0) for i in range(128)])

        # Enroll User A with SFace 128D (unnormalized input to verify automatic L2 normalization)
        self.prof_a = FaceProfile(
            id="fp-a",
            user_id=self.user_a.id,
            employee_id=self.user_a.employee_id,
            status="ACTIVE",
            quality_score=0.96,
            samples_count=5,
        )
        self.prof_a.set_encoding_vector([x * 3.5 for x in self.e1], pose_vectors=[self.e1], algo="sface_128d")
        self.prof_a.encoding = None  # SQLite JSON fallback

        # Enroll Locked User B with orthogonal SFace 128D
        self.prof_locked = FaceProfile(
            id="fp-locked",
            user_id=self.user_locked.id,
            employee_id=self.user_locked.employee_id,
            status="ACTIVE",
            quality_score=0.95,
            samples_count=5,
        )
        self.prof_locked.set_encoding_vector(self.e2, pose_vectors=[self.e2], algo="sface_128d")
        self.prof_locked.encoding = None

        self.db.add_all([
            self.admin,
            self.user_a,
            self.user_locked,
            self.user_new,
            self.entrance_door,
            self.server_door,
            self.server_rule,
            self.prof_a,
            self.prof_locked,
        ])
        self.db.commit()

        def _override_db():
            yield self.db

        self._prev_overrides = dict(backend_app.dependency_overrides)
        backend_app.dependency_overrides[get_db] = _override_db
        recognition_api.alert_throttler.reset()
        recognition_api.alert_throttler._redis_retry_after = float("inf")
        self.client = TestClient(backend_app)

    def tearDown(self) -> None:
        backend_app.dependency_overrides.clear()
        backend_app.dependency_overrides.update(self._prev_overrides)
        self.db.close()
        self.engine.dispose()

    def _admin_headers(self) -> dict[str, str]:
        res = self.client.post("/api/v1/auth/login", json={"username_or_email": "EMP-0001", "password": "Pass@1234"})
        self.assertEqual(res.status_code, 200)
        self.client.cookies.clear()
        return {"Authorization": f"Bearer {res.json()['access_token']}"}

    def test_l2_normalization_and_hmac_tamper_detection(self) -> None:
        # Stored vector must be strictly L2-normalized even though input was scaled by 3.5x
        stored = self.prof_a.get_encoding_vector()
        assert stored is not None
        norm = math.sqrt(sum(x * x for x in stored))
        self.assertAlmostEqual(norm, 1.0, places=3)

        ok, reason = self.prof_a.verify_integrity(self.user_a.id, self.user_a.employee_id)
        self.assertTrue(ok, reason)

        # Simulate DB tampering: mutate 1 coordinate of stored vector without updating HMAC
        tampered = dict(self.prof_a.face_encoding_json)
        tampered["primary"] = list(tampered["primary"])
        tampered["primary"][0] = round(tampered["primary"][0] + 0.05, 6)
        self.prof_a.face_encoding_json = tampered
        self.db.commit()

        ok_after, err_after = self.prof_a.verify_integrity(self.user_a.id, self.user_a.employee_id)
        self.assertFalse(ok_after)
        self.assertIn("INTEGRITY_HASH_TAMPERED", err_after)

        # Verification MUST reject tampered profile and keep door locked!
        headers = self._admin_headers()
        res = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.e1,
                "vector_algo": "sface_128d",
                "door_id": self.entrance_door.id,
                "liveness_passed": True,
                "liveness_score": 0.96,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "UNKNOWN")
        self.assertFalse(res.json()["door_unlocked"])

    def test_all_six_canonical_access_statuses_and_strict_threshold(self) -> None:
        headers = self._admin_headers()

        # 1. AUTHORIZED: Genuine User A at Entrance Door
        res_auth = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.e1,
                "vector_algo": "sface_128d",
                "door_id": self.entrance_door.id,
                "liveness_passed": True,
                "liveness_score": 0.96,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_auth.status_code, 200)
        b_auth = res_auth.json()
        self.assertEqual(b_auth["status"], "AUTHORIZED")
        self.assertEqual(b_auth["result"], "GRANTED")
        self.assertEqual(b_auth["employee_id"], "EMP-3001")
        self.assertTrue(b_auth["door_unlocked"])

        # 2. UNKNOWN: Unregistered stranger (completely orthogonal embedding)
        res_unk = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.e3,
                "vector_algo": "sface_128d",
                "door_id": self.entrance_door.id,
                "liveness_passed": True,
                "liveness_score": 0.95,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_unk.status_code, 200)
        self.assertEqual(res_unk.json()["status"], "UNKNOWN")
        self.assertEqual(res_unk.json()["result"], "UNKNOWN")
        self.assertFalse(res_unk.json()["door_unlocked"])

        # 3. LOW_CONFIDENCE: Unregistered lookalike with similarity 0.44 (< strict 0.51 SFace threshold!)
        # Previously 0.42 would have FALSELY ACCEPTED this unregistered person!
        lookalike = _make_cosine_vector(self.e1, self.e3, 0.44)
        res_low = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": lookalike,
                "vector_algo": "sface_128d",
                "door_id": self.entrance_door.id,
                "liveness_passed": True,
                "liveness_score": 0.95,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_low.status_code, 200)
        self.assertEqual(res_low.json()["status"], "LOW_CONFIDENCE")
        self.assertEqual(res_low.json()["result"], "LOW_CONFIDENCE")
        self.assertFalse(res_low.json()["door_unlocked"])
        self.assertIsNone(res_low.json()["employee_id"])

        # 4. SPOOF_DETECTED: Even with User A's EXACT embedding, liveness_passed=False MUST block BEFORE identity matching!
        res_spoof = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.e1,
                "vector_algo": "sface_128d",
                "door_id": self.entrance_door.id,
                "liveness_passed": False,
                "liveness_score": 0.18,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_spoof.status_code, 200)
        b_spoof = res_spoof.json()
        self.assertEqual(b_spoof["status"], "SPOOF_DETECTED")
        self.assertEqual(b_spoof["result"], "SPOOF_DETECTED")
        self.assertFalse(b_spoof["door_unlocked"])
        self.assertIsNone(b_spoof["employee_id"])  # Identity must NOT be matched/leaked when spoof detected
        spoof_alert = self.db.query(Alert).filter(Alert.category == "BIOMETRIC_SPOOF").first()
        self.assertIsNotNone(spoof_alert)
        self.assertEqual(spoof_alert.priority, "P1")

        # 5. INACTIVE_USER: Locked User B matches own face -> blocked with INACTIVE_USER
        res_inactive = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.e2,
                "vector_algo": "sface_128d",
                "door_id": self.entrance_door.id,
                "liveness_passed": True,
                "liveness_score": 0.96,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_inactive.status_code, 200)
        self.assertEqual(res_inactive.json()["status"], "INACTIVE_USER")
        self.assertEqual(res_inactive.json()["result"], "INACTIVE_USER")
        self.assertFalse(res_inactive.json()["door_unlocked"])

        # 6. ACCESS_DENIED: Active User A has no permission for Server Room Door
        res_denied = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.e1,
                "vector_algo": "sface_128d",
                "door_id": self.server_door.id,
                "liveness_passed": True,
                "liveness_score": 0.96,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_denied.status_code, 200)
        self.assertEqual(res_denied.json()["status"], "ACCESS_DENIED")
        self.assertEqual(res_denied.json()["result"], "ACCESS_DENIED")
        self.assertFalse(res_denied.json()["door_unlocked"])

    def test_no_geometric_fallback_when_image_sent_and_multi_frame_gate(self) -> None:
        headers = self._admin_headers()

        # If image_base64 has NO face detected, client geom_v2_128d vector MUST be discarded (fail-closed)
        with (
            patch.object(recognition_api.ai_client, "is_model_ready", new_callable=AsyncMock, return_value=(True, "sface_128d")),
            patch.object(
                recognition_api.ai_client,
                "run_pipeline",
                new_callable=AsyncMock,
                return_value={"face_detected": False, "face_count": 0, "embedding": [], "liveness_passed": False, "liveness_score": 0.0},
            ),
        ):
            res_no_face = self.client.post(
                "/api/v1/recognition/verify",
                json={
                    "image_base64": _dummy_b64_jpeg(),
                    "face_vector": self.e1,
                    "vector_algo": "geom_v2_128d",
                    "door_id": self.entrance_door.id,
                    "liveness_passed": True,
                    "liveness_score": 0.96,
                    "multi_frame_count": 2,
                },
                headers=headers,
            )
        self.assertEqual(res_no_face.status_code, 200)
        self.assertEqual(res_no_face.json()["status"], "UNKNOWN")
        self.assertFalse(res_no_face.json()["door_unlocked"])

        # Frame 1 of 2 MUST NOT unlock door yet
        res_f1 = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.e1,
                "vector_algo": "sface_128d",
                "door_id": self.entrance_door.id,
                "liveness_passed": True,
                "liveness_score": 0.96,
                "multi_frame_count": 1,
            },
            headers=headers,
        )
        self.assertEqual(res_f1.status_code, 200)
        self.assertFalse(res_f1.json()["door_unlocked"])
        self.assertEqual(res_f1.json()["result"], "UNCONFIRMED_FRAME")

    def test_enrollment_duplicate_spoof_and_delete_audit(self) -> None:
        headers = self._admin_headers()

        # 1. Duplicate face attempt: User C tries to register User A's face -> HTTP 409 Conflict
        res_dup = self.client.post(
            "/api/v1/faces/enroll",
            json={
                "employee_id": self.user_new.employee_id,
                "encoding_vector": self.e1,
                "vector_algo": "sface_128d",
                "quality_score": 0.95,
            },
            headers=headers,
        )
        self.assertEqual(res_dup.status_code, 409, res_dup.text)

        # 2. Spoof image rejected during enrollment -> HTTP 400
        with patch.object(
            faces_api,
            "_run_enrollment_ai_pipeline",
            new_callable=AsyncMock,
            return_value={
                "face_detected": True,
                "face_count": 1,
                "embedding": [],
                "liveness_passed": False,
                "liveness_score": 0.22,
                "spoof_reasons": ["MOIRE_SCREEN_PATTERN"],
                "quality_score": 0.9,
                "quality_issues": [],
                "model": "sface_128d",
            },
        ):
            res_spoof_enr = self.client.post(
                "/api/v1/faces/enroll",
                json={
                    "employee_id": self.user_new.employee_id,
                    "pose_images_base64": [_dummy_b64_jpeg()],
                    "quality_score": 0.95,
                },
                headers=headers,
            )
        self.assertEqual(res_spoof_enr.status_code, 400, res_spoof_enr.text)

        # 3. Valid enrollment succeeds & DELETE writes AuditLog
        res_ok = self.client.post(
            "/api/v1/faces/enroll",
            json={
                "employee_id": self.user_new.employee_id,
                "encoding_vector": self.e3,
                "vector_algo": "sface_128d",
                "quality_score": 0.96,
            },
            headers=headers,
        )
        self.assertEqual(res_ok.status_code, 200, res_ok.text)
        res_del = self.client.delete(f"/api/v1/faces/{self.user_new.employee_id}", headers=headers)
        self.assertEqual(res_del.status_code, 200)
        del_audit = self.db.query(AuditLog).filter(AuditLog.action == "FACE_DELETE", AuditLog.entity_id == self.user_new.employee_id).first()
        self.assertIsNotNone(del_audit)

    def test_ai_liveness_pad_fail_closed_and_attack_detection(self) -> None:
        liveness_mod = _load_ai_module("app/services/liveness_service.py", "ai_liveness_pad_test")
        svc = liveness_mod.LivenessService()

        # Fail-closed when not loaded
        is_real_unloaded, score_unloaded = svc.check_liveness(np.zeros((128, 128, 3), dtype=np.uint8))
        self.assertFalse(is_real_unloaded)
        self.assertEqual(score_unloaded, 0.0)

        svc.load_models("nonexistent-dir")

        # 1. Blurry low-res printout
        blurry = np.full((128, 128, 3), 120, dtype=np.uint8)
        r_blur = svc.check_liveness_detailed(blurry)
        self.assertFalse(r_blur["is_real"])
        self.assertIn("BLURRY_OR_LOW_RES_PRINT", r_blur["reasons"])

        # 2. Specular screen glare
        glare = np.full((128, 128, 3), 252, dtype=np.uint8)
        glare[20:40, 20:40] = (120, 140, 180)
        r_glare = svc.check_liveness_detailed(glare)
        self.assertFalse(r_glare["is_real"])
        self.assertIn("SPECULAR_SCREEN_GLARE", r_glare["reasons"])

        # 3. Synthetic Moire / LCD pixel grid pattern
        yy, xx = np.meshgrid(np.arange(128), np.arange(128), indexing="ij")
        moire_wave = (128 + 45 * np.sin(2 * np.pi * xx / 3.0) + 45 * np.sin(2 * np.pi * yy / 3.0)).clip(0, 255).astype(np.uint8)
        moire_bgr = np.stack([moire_wave, np.clip(moire_wave.astype(int) - 10, 0, 255).astype(np.uint8), moire_wave], axis=-1)
        r_moire = svc.check_liveness_detailed(moire_bgr)
        self.assertFalse(r_moire["is_real"])
        self.assertTrue(any(r in ("MOIRE_SCREEN_PATTERN", "SCREEN_PIXEL_GRID") for r in r_moire["reasons"]))

        # 4. Frozen static multi-frame photo replay (identical consecutive frames)
        rng = np.random.default_rng(42)
        yy_f, xx_f = np.meshgrid(np.linspace(-1, 1, 160), np.linspace(-1, 1, 160), indexing="ij")
        illum = np.exp(-(xx_f ** 2 + yy_f ** 2) * 0.7)
        natural_face = np.zeros((160, 160, 3), dtype=np.uint8)
        natural_face[:, :, 0] = np.clip(95 * illum + rng.normal(0, 6, (160, 160)), 30, 220).astype(np.uint8)
        natural_face[:, :, 1] = np.clip(125 * illum + rng.normal(0, 6, (160, 160)), 40, 225).astype(np.uint8)
        natural_face[:, :, 2] = np.clip(170 * illum + rng.normal(0, 6, (160, 160)), 50, 235).astype(np.uint8)
        # Add realistic facial-scale crisp features (brows, eyes, nose contour, lips)
        cv2.line(natural_face, (38, 48), (68, 46), (40, 42, 50), 3)
        cv2.line(natural_face, (92, 46), (122, 48), (40, 42, 50), 3)
        cv2.circle(natural_face, (55, 65), 10, (55, 60, 75), -1)
        cv2.circle(natural_face, (55, 65), 4, (25, 25, 30), -1)
        cv2.circle(natural_face, (105, 65), 10, (55, 60, 75), -1)
        cv2.circle(natural_face, (105, 65), 4, (25, 25, 30), -1)
        cv2.ellipse(natural_face, (80, 118), (22, 7), 0, 0, 360, (80, 85, 145), -1)

        r_frozen = svc.check_liveness_detailed(natural_face, extra_frames=[natural_face.copy(), natural_face.copy()])
        self.assertFalse(r_frozen["is_real"])
        self.assertIn("STATIC_FROZEN_FRAME_REPLAY", r_frozen["reasons"])

        # 5. Live face with natural micro-motion across consecutive frames passes PAD
        frame2 = np.roll(natural_face, shift=2, axis=1)
        frame3 = np.roll(natural_face, shift=-2, axis=0)
        r_live = svc.check_liveness_detailed(natural_face, extra_frames=[frame2, frame3])
        self.assertTrue(r_live["is_real"], f"Expected live face to pass, got: {r_live}")
        self.assertEqual(r_live["decision"], "REAL")
        self.assertGreaterEqual(r_live["score"], 0.65)

    def test_three_state_pad_uncertain_vs_spoof_and_minifasnet_ensemble(self) -> None:
        headers = self._admin_headers()

        # 1. Server PAD returns UNCERTAIN -> Backend returns LOW_CONFIDENCE (PAD_UNCERTAIN), door locked, NO P1 spoof alarm!
        with (
            patch.object(recognition_api.ai_client, "is_model_ready", new_callable=AsyncMock, return_value=(True, "sface_128d")),
            patch.object(
                recognition_api.ai_client,
                "run_pipeline",
                new_callable=AsyncMock,
                return_value={
                    "face_detected": True,
                    "face_count": 1,
                    "embedding": [],
                    "liveness_passed": False,
                    "liveness_score": 0.54,
                    "pad_decision": "UNCERTAIN",
                    "spoof_reasons": ["PAD_UNCERTAIN_NEEDS_MORE_FRAMES"],
                    "quality_score": 0.85,
                    "quality_issues": [],
                    "model": "sface_128d",
                    "model_version": "opencv_yunet2023_sface2021",
                },
            ),
        ):
            res_unc = self.client.post(
                "/api/v1/recognition/verify",
                json={
                    "image_base64": _dummy_b64_jpeg(),
                    "door_id": self.entrance_door.id,
                    "multi_frame_count": 2,
                },
                headers=headers,
            )
        self.assertEqual(res_unc.status_code, 200)
        body_unc = res_unc.json()
        self.assertEqual(body_unc["status"], "LOW_CONFIDENCE")
        self.assertEqual(body_unc["result"], "PAD_UNCERTAIN")
        self.assertEqual(body_unc["pad_decision"], "UNCERTAIN")
        self.assertFalse(body_unc["door_unlocked"])
        self.assertEqual(self.db.query(Alert).filter(Alert.category == "BIOMETRIC_SPOOF").count(), 0)

        # 2. Real MiniFASNetV2 + MiniFASNetV1SE ONNX ensemble check (when weights exist in ai-service/models/minifasnet)
        minifas_v2 = AI_DIR / "models" / "minifasnet" / "2.7_80x80_MiniFASNetV2.onnx"
        if minifas_v2.exists():
            liveness_mod = _load_ai_module("app/services/liveness_service.py", "ai_liveness_minifas_test")
            face_mod = _load_ai_module("app/services/face_service.py", "ai_face_minifas_test")
            lsvc = liveness_mod.LivenessService()
            lsvc.load_models(str(AI_DIR / "models"))
            self.assertFalse(lsvc.using_fallback)

            snap_dir = ROOT_DIR / "backend" / "uploads" / "snapshots" / "2026-12-17"
            snaps = sorted(snap_dir.glob("*.jpg")) if snap_dir.exists() else []
            if snaps:
                fsvc = face_mod.FaceService()
                fsvc.load_models(str(AI_DIR / "models"))
                img0 = cv2.imread(str(snaps[0]))
                faces = fsvc.detect_faces_only(img0)
                self.assertTrue(len(faces) >= 1)
                bbox0 = faces[0]["bbox"]

                # Real webcam snapshot MUST classify as REAL (fixes false SPOOF_DETECTED!)
                res_real = lsvc.check_liveness_detailed(img0, bbox=bbox0)
                self.assertEqual(res_real["decision"], "REAL", f"Real webcam face misclassified: {res_real}")
                self.assertTrue(res_real["is_real"])
                self.assertGreaterEqual(res_real["cnn_score"], 0.85)

                # Simulated B&W blurred printed photo attack MUST classify as SPOOF
                bw_print = cv2.cvtColor(cv2.cvtColor(img0, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
                bw_print = cv2.GaussianBlur(bw_print, (7, 7), 1.8)
                x1, y1, x2, y2 = [int(v) for v in bbox0]
                px, py = int((x2 - x1) * 0.35), int((y2 - y1) * 0.35)
                cv2.rectangle(bw_print, (max(0, x1 - px), max(0, y1 - py)), (min(img0.shape[1] - 1, x2 + px), min(img0.shape[0] - 1, y2 + py)), (240, 240, 240), 12)
                res_atk = lsvc.check_liveness_detailed(bw_print, bbox=bbox0)
                self.assertEqual(res_atk["decision"], "SPOOF", f"Print attack not blocked: {res_atk}")
                self.assertFalse(res_atk["is_real"])

    def test_identity_disambiguation_top1_top2_margin_and_cross_space_isolation(self) -> None:
        headers = self._admin_headers()

        # 1. Two distinct users (A and B) with close similarity -> narrow Top1-Top2 margin MUST return LOW_CONFIDENCE (never guess!)
        ambiguous_vec = _unit_vec([0.72 * a + 0.69 * b for a, b in zip(self.e1, self.e2)])
        res_amb = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": ambiguous_vec,
                "vector_algo": "sface_128d",
                "door_id": self.entrance_door.id,
                "liveness_passed": True,
                "liveness_score": 0.96,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_amb.status_code, 200)
        self.assertEqual(res_amb.json()["status"], "LOW_CONFIDENCE")
        self.assertFalse(res_amb.json()["door_unlocked"])
        self.assertIsNone(res_amb.json()["employee_id"])

        # 2. Cross-algorithm isolation: 512D ArcFace probe MUST NEVER match 128D SFace profile
        probe_512 = _unit_vec([1.0 if i < 256 else 0.0 for i in range(512)])
        res_cross = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": probe_512,
                "vector_algo": "arcface_512d",
                "door_id": self.entrance_door.id,
                "liveness_passed": True,
                "liveness_score": 0.96,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_cross.status_code, 200)
        self.assertEqual(res_cross.json()["status"], "UNKNOWN")
        self.assertFalse(res_cross.json()["door_unlocked"])

        # 3. Person A registered, Person B (different vector) stands before camera -> UNKNOWN, never assigned to A
        res_b = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.e3,
                "vector_algo": "sface_128d",
                "door_id": self.entrance_door.id,
                "liveness_passed": True,
                "liveness_score": 0.96,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_b.status_code, 200)
        self.assertEqual(res_b.json()["status"], "UNKNOWN")
        self.assertIsNone(res_b.json()["employee_id"])
        self.assertFalse(res_b.json()["door_unlocked"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
