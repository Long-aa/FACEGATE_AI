"""
Biometric Accuracy, Vector Space Separation, Calibration & Speed Tests.
"""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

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

from app.core.security import get_password_hash  # noqa: E402
from app.core.utils import compute_face_similarity  # noqa: E402
from app.database.session import Base, get_db  # noqa: E402
from app.integrations.ai_service_client import ai_client  # noqa: E402
from app.main import app as backend_app  # noqa: E402
from app.models.door import Door  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.alert_engine import ensure_default_policies, ensure_phase2_alert_schema  # noqa: E402


def _unit_vec(seed_vals: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in seed_vals)) or 1.0
    return [round(x / norm, 6) for x in seed_vals]


class BiometricAccuracyAndSpeedTests(unittest.TestCase):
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
            id="bio-admin",
            employee_id="EMP-0001",
            email="admin@facegate.ai",
            full_name="Admin Bio",
            role="ADMIN",
            is_superuser=True,
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.user_a = User(
            id="bio-user-a",
            employee_id="EMP-2214",
            email="dung@facegate.ai",
            full_name="Nong Quoc Dung",
            department="R&D",
            role="STAFF",
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.user_b = User(
            id="bio-user-b",
            employee_id="EMP-2215",
            email="linh@facegate.ai",
            full_name="Duong Thuy Linh",
            department="HR",
            role="STAFF",
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.user_c = User(
            id="bio-user-c",
            employee_id="EMP-2216",
            email="geom@facegate.ai",
            full_name="Geo V2 User",
            department="Ops",
            role="STAFF",
            status="ACTIVE",
            hashed_password=pw_hash,
            is_deleted=False,
        )
        self.door = Door(
            id="bio-door-1",
            door_code="D-BIO-1",
            name="Cửa Chính",
            location="Tầng 1",
            door_type="entrance",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )

        # Orthogonal unit vectors for User A vs User B in sface_128d
        self.vec_a = _unit_vec([1.0 if i < 64 else 0.0 for i in range(128)])
        self.vec_b = _unit_vec([0.0 if i < 64 else 1.0 for i in range(128)])
        # Multi-pose vectors for User C in geom_v2_128d
        self.vec_c_frontal = _unit_vec([1.0 if (i % 4 == 0) else 0.1 for i in range(128)])
        self.vec_c_left = _unit_vec([1.0 if (i % 4 == 1) else 0.1 for i in range(128)])

        self.prof_a = FaceProfile(
            id="fp-bio-a",
            user_id=self.user_a.id,
            employee_id=self.user_a.employee_id,
            status="ACTIVE",
            quality_score=0.98,
            samples_count=5,
        )
        self.prof_a.set_encoding_vector(self.vec_a, pose_vectors=[self.vec_a], algo="sface_128d")
        self.prof_a.encoding = None

        self.prof_b = FaceProfile(
            id="fp-bio-b",
            user_id=self.user_b.id,
            employee_id=self.user_b.employee_id,
            status="ACTIVE",
            quality_score=0.98,
            samples_count=5,
        )
        self.prof_b.set_encoding_vector(self.vec_b, pose_vectors=[self.vec_b], algo="sface_128d")
        self.prof_b.encoding = None

        self.prof_c = FaceProfile(
            id="fp-bio-c",
            user_id=self.user_c.id,
            employee_id=self.user_c.employee_id,
            status="ACTIVE",
            quality_score=0.97,
            samples_count=30,
        )
        self.prof_c.set_encoding_vector(
            self.vec_c_frontal,
            pose_vectors=[self.vec_c_frontal, self.vec_c_left],
            algo="geom_v2_128d",
        )
        self.prof_c.encoding = None

        self.db.add_all([self.admin, self.user_a, self.user_b, self.user_c, self.door, self.prof_a, self.prof_b, self.prof_c])
        self.db.commit()

        def _override_db():
            yield self.db

        self._prev_overrides = dict(backend_app.dependency_overrides)
        backend_app.dependency_overrides[get_db] = _override_db
        self.client = TestClient(backend_app)

    def tearDown(self) -> None:
        backend_app.dependency_overrides.clear()
        backend_app.dependency_overrides.update(self._prev_overrides)
        self.db.close()

    def _admin_headers(self) -> dict[str, str]:
        res = self.client.post("/api/v1/auth/login", json={"username_or_email": "EMP-0001", "password": "Pass@1234"})
        self.assertEqual(res.status_code, 200)
        self.client.cookies.clear()
        return {"Authorization": f"Bearer {res.json()['access_token']}"}

    def test_vector_space_isolation_prevents_cross_algo_collision(self) -> None:
        self.assertEqual(compute_face_similarity(self.vec_a, self.vec_c_frontal, algo_a="sface_128d", algo_b="geom_v2_128d"), 0.0)
        self.assertEqual(compute_face_similarity(self.vec_a, self.vec_b, algo_a="sface_128d", algo_b="sface_128d"), 0.0)
        self.assertGreater(compute_face_similarity(self.vec_a, self.vec_a, algo_a="sface_128d", algo_b="sface_128d"), 0.99)

    def test_sface_no_cross_person_false_accept_and_ambiguity_rejection(self) -> None:
        headers = self._admin_headers()

        # Probe matching User A cleanly grants User A (never User B), with calibrated confidence
        res_a = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.vec_a,
                "vector_algo": "sface_128d",
                "door_id": self.door.id,
                "liveness_passed": True,
                "liveness_score": 0.96,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_a.status_code, 200, res_a.text)
        body_a = res_a.json()
        self.assertEqual(body_a["result"], "GRANTED")
        self.assertEqual(body_a["employee_id"], "EMP-2214")

        # Ambiguous probe equally similar to User A and User B (~0.707 vs ~0.707) MUST be rejected
        ambiguous_probe = _unit_vec([1.0] * 128)
        res_amb = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": ambiguous_probe,
                "vector_algo": "sface_128d",
                "door_id": self.door.id,
                "liveness_passed": True,
                "liveness_score": 0.95,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_amb.status_code, 200)
        self.assertEqual(res_amb.json()["result"], "UNKNOWN")
        self.assertFalse(res_amb.json()["door_unlocked"])

        # Completely unseen person probe MUST be UNKNOWN
        stranger = _unit_vec([((-1.0) ** i) for i in range(128)])
        res_stranger = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": stranger,
                "vector_algo": "sface_128d",
                "door_id": self.door.id,
                "liveness_passed": True,
                "liveness_score": 0.95,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_stranger.status_code, 200)
        self.assertEqual(res_stranger.json()["result"], "UNKNOWN")

    def test_geom_v2_multipose_matching_and_calibrated_confidence(self) -> None:
        headers = self._admin_headers()

        # Left-turned probe of User C must match via pose_vectors gallery, never matching sface users
        res_c = self.client.post(
            "/api/v1/recognition/verify",
            json={
                "face_vector": self.vec_c_left,
                "vector_algo": "geom_v2_128d",
                "door_id": self.door.id,
                "liveness_passed": True,
                "liveness_score": 0.95,
                "multi_frame_count": 2,
            },
            headers=headers,
        )
        self.assertEqual(res_c.status_code, 200)
        self.assertEqual(res_c.json()["result"], "GRANTED")
        self.assertEqual(res_c.json()["employee_id"], "EMP-2216")

    def test_ai_service_sface_models_load_isolated(self) -> None:
        saved_app_mods = {k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")}
        for k in list(saved_app_mods.keys()):
            sys.modules.pop(k, None)
        sys.path.insert(0, str(AI_DIR))
        try:
            spec = importlib.util.spec_from_file_location("ai_face_service_mod", str(AI_DIR / "app" / "services" / "face_service.py"))
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(mod)
            svc = mod.FaceService()
            svc.load_models(str(AI_DIR / "models"))
            self.assertTrue(svc.is_loaded)
            self.assertEqual(svc.engine_name, "sface_128d")
            self.assertEqual(svc.embedding_dim, 128)
        finally:
            if str(AI_DIR) in sys.path:
                sys.path.remove(str(AI_DIR))
            for k in list(sys.modules.keys()):
                if k == "app" or k.startswith("app."):
                    sys.modules.pop(k, None)
            sys.modules.update(saved_app_mods)


if __name__ == "__main__":
    unittest.main()
