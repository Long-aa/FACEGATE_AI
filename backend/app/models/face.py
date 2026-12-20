"""
Face profile and embedding model for FaceGate AI.
Provides:
- Strict L2 normalization of stored biometric embeddings (primary centroid & multi-angle poses)
- Cryptographic HMAC-SHA256 integrity binding to (user_id, employee_id, algo, embeddings)
- Tamper / cross-user swap detection via verify_integrity()
"""
from datetime import datetime
import hashlib
import hmac
import json
import logging
import math
import uuid
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
    inspect,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

logger = logging.getLogger(__name__)
_PG_VECTOR_CAPS: Dict[str, Any] = {
    "pgvector_installed": False,
    "embedding_512_is_bytea": False,
    "embedding_128_ready": False,
}

try:
    from pgvector.sqlalchemy import Vector  # type: ignore[import-untyped, import-not-found]
    PGVECTOR_AVAILABLE = True
except (ImportError, ModuleNotFoundError):
    from sqlalchemy.types import UserDefinedType

    class Vector(UserDefinedType):  # type: ignore
        """Fallback UserDefinedType when pgvector package/extension is not installed."""
        cache_ok = True

        def __init__(self, dim: Optional[int] = None):
            self.dim = dim

        def get_col_spec(self, **kw: Any) -> str:
            return "DOUBLE PRECISION[]"

        def bind_processor(self, dialect: Any) -> Any:
            if dialect.name == "sqlite":
                def process(value: Any) -> Any:
                    return json.dumps(value) if isinstance(value, (list, tuple)) else value
                return process
            return None

        def result_processor(self, dialect: Any, coltype: Any) -> Any:
            if dialect.name == "sqlite":
                def process(value: Any) -> Any:
                    if isinstance(value, str):
                        try:
                            return json.loads(value)
                        except Exception:
                            return value
                    return value
                return process
            return None

    PGVECTOR_AVAILABLE = False

from app.core.config import settings
from app.core.utils import l2_normalize, validate_embedding_vector
from app.database.session import Base


def _resolve_biometric_signing_keys() -> Tuple[str, Optional[str]]:
    """
    Return (primary_key, legacy_fallback_key) so JWT SECRET_KEY rotation
    does not invalidate existing enrolled FaceProfiles during transition.
    """
    bio_key = (getattr(settings, "BIOMETRIC_INTEGRITY_KEY", None) or "").strip()
    jwt_key = (getattr(settings, "SECRET_KEY", None) or "").strip()
    if bio_key:
        legacy = jwt_key if (jwt_key and jwt_key != bio_key) else None
        return bio_key, legacy
    return (jwt_key or "facegate-integrity-key"), None


def _compute_embedding_hmac(
    *,
    user_id: Optional[str],
    employee_id: Optional[str],
    algo: str,
    primary: List[float],
    poses: List[List[float]],
    secret_key: Optional[str] = None,
) -> str:
    """Compute HMAC-SHA256 binding a biometric profile strictly to its owner and vectors."""
    canonical = json.dumps(
        {
            "uid": user_id or "",
            "eid": employee_id or "",
            "algo": algo,
            "dim": len(primary),
            "primary": [round(float(x), 6) for x in primary],
            "poses": [[round(float(x), 6) for x in p] for p in poses],
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    resolved_key = secret_key or _resolve_biometric_signing_keys()[0]
    return hmac.new(resolved_key.encode("utf-8"), canonical, hashlib.sha256).hexdigest()


class FaceProfile(Base):
    __tablename__ = "face_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        unique=True,
        index=True,
    )
    employee_id: Mapped[str] = mapped_column(String(50), nullable=False, unique=True, index=True)

    # Store embedding vector in native PostgreSQL float array and JSONB
    encoding: Mapped[Any] = mapped_column(ARRAY(Float), nullable=True)
    face_encoding_json: Mapped[Any] = mapped_column(JSONB, nullable=True)

    # pgvector HNSW embeddings (512D ArcFace + 128D SFace)
    embedding: Mapped[Any] = mapped_column(Vector(512), nullable=True)
    embedding_128: Mapped[Any] = mapped_column(Vector(128), nullable=True)

    status: Mapped[str] = mapped_column(String(50), default="ACTIVE", nullable=False, index=True)  # PENDING, ACTIVE, FAILED, CANCELLED
    quality_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    samples_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    master_photo_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    registered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now())
    registered_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    user: Mapped[Optional[Any]] = relationship("User", back_populates="face_profile")

    def _infer_algo(self, vec: Optional[List[float]]) -> str:
        if isinstance(self.face_encoding_json, dict) and self.face_encoding_json.get("algo"):
            return str(self.face_encoding_json["algo"])
        if vec and len(vec) >= 256:
            return "arcface_512d"
        return "legacy_128d"

    def get_algorithm(self) -> str:
        """Return algorithm identifier for primary stored vector."""
        if isinstance(self.face_encoding_json, dict) and self.face_encoding_json.get("algo"):
            return str(self.face_encoding_json["algo"])
        vec = self.get_encoding_vector()
        if vec and len(vec) >= 256:
            return "arcface_512d"
        return "legacy_128d"

    def get_model_version(self) -> str:
        """Return explicit model version metadata for audit & cross-model safety."""
        if isinstance(self.face_encoding_json, dict) and self.face_encoding_json.get("model_version"):
            return str(self.face_encoding_json["model_version"])
        algo = self.get_algorithm()
        if algo == "arcface_512d":
            return "insightface_buffalo_l_w600k_r50"
        if algo == "sface_128d":
            return "opencv_yunet2023_sface2021"
        return algo

    def get_encoding_vector(self) -> Optional[List[float]]:
        """Return the primary vector as a Python list of floats."""
        if self.encoding is not None:
            return [float(x) for x in self.encoding]
        if self.face_encoding_json is not None:
            if isinstance(self.face_encoding_json, list):
                return [float(x) for x in self.face_encoding_json]
            if isinstance(self.face_encoding_json, dict):
                primary = self.face_encoding_json.get("primary")
                if isinstance(primary, list):
                    return [float(x) for x in primary]
        return None

    def get_pose_vectors(self) -> List[List[float]]:
        """Return all enrolled pose vectors (multi-angle gallery) or fallback to [primary]."""
        if isinstance(self.face_encoding_json, dict):
            poses = self.face_encoding_json.get("poses")
            if isinstance(poses, list) and len(poses) > 0:
                valid = [[float(x) for x in p] for p in poses if isinstance(p, list) and len(p) > 0]
                if valid:
                    return valid
        primary = self.get_encoding_vector()
        return [primary] if primary else []

    def get_geom_vector(self) -> Tuple[Optional[List[float]], List[List[float]], Optional[str]]:
        """Return secondary geometry vector only if explicitly stored on non-deep legacy profiles."""
        if isinstance(self.face_encoding_json, dict):
            # Security invariant: deep CNN profiles must NEVER fall back to weak client geometric landmarks
            if self.face_encoding_json.get("algo") in ("sface_128d", "arcface_512d"):
                return None, [], None
            gp = self.face_encoding_json.get("geom_primary")
            gposes = self.face_encoding_json.get("geom_poses")
            galgo = self.face_encoding_json.get("geom_algo")
            primary = [float(x) for x in gp] if isinstance(gp, list) and gp else None
            poses = [[float(x) for x in p] for p in gposes if isinstance(p, list) and p] if isinstance(gposes, list) else []
            if primary and not poses:
                poses = [primary]
            return primary, poses, (str(galgo) if galgo else None)
        return None, [], None

    def has_vector(self) -> bool:
        """Return True if profile has valid finite non-zero encoding vector."""
        vec = self.get_encoding_vector()
        ok, _ = validate_embedding_vector(vec)
        return ok

    def verify_integrity(
        self,
        expected_user_id: Optional[str] = None,
        expected_employee_id: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Verify biometric vector integrity, L2 normalization validity, and owner binding.
        Detects corrupted vectors, modified embeddings, or cross-user DB tampering.
        """
        vec = self.get_encoding_vector()
        ok, reason = validate_embedding_vector(vec)
        if not ok or vec is None:
            return False, f"INVALID_VECTOR:{reason}"

        algo = self.get_algorithm()
        if algo in ("sface_128d", "arcface_512d"):
            expected_dim = 512 if algo == "arcface_512d" else 128
            if len(vec) != expected_dim:
                return False, f"VECTOR_DIM_MISMATCH:{len(vec)}!={expected_dim}"
            norm = math.sqrt(sum(x * x for x in vec))
            if not (0.95 <= norm <= 1.05):
                return False, f"VECTOR_NOT_L2_NORMALIZED:{norm:.4f}"

        if expected_user_id and self.user_id and self.user_id != expected_user_id:
            return False, "OWNER_USER_ID_MISMATCH"
        if expected_employee_id and self.employee_id != expected_employee_id:
            return False, "OWNER_EMPLOYEE_ID_MISMATCH"

        if isinstance(self.face_encoding_json, dict):
            stored_uid = self.face_encoding_json.get("owner_user_id")
            stored_eid = self.face_encoding_json.get("owner_employee_id")
            if stored_uid and self.user_id and stored_uid != self.user_id:
                return False, "JSON_OWNER_USER_MISMATCH"
            if stored_eid and stored_eid != self.employee_id:
                return False, "JSON_OWNER_EMP_MISMATCH"

            stored_hash = self.face_encoding_json.get("integrity_hash")
            if stored_hash:
                poses = self.get_pose_vectors()
                primary_key, legacy_key = _resolve_biometric_signing_keys()
                expected_hash = _compute_embedding_hmac(
                    user_id=stored_uid or self.user_id,
                    employee_id=stored_eid or self.employee_id,
                    algo=algo,
                    primary=vec,
                    poses=poses,
                    secret_key=primary_key,
                )
                if not hmac.compare_digest(str(stored_hash), expected_hash):
                    if legacy_key:
                        legacy_hash = _compute_embedding_hmac(
                            user_id=stored_uid or self.user_id,
                            employee_id=stored_eid or self.employee_id,
                            algo=algo,
                            primary=vec,
                            poses=poses,
                            secret_key=legacy_key,
                        )
                        if hmac.compare_digest(str(stored_hash), legacy_hash):
                            return True, "OK_LEGACY_KEY"
                    return False, "INTEGRITY_HASH_TAMPERED"

        return True, "OK"

    def set_encoding_vector(
        self,
        vec: List[float],
        pose_vectors: Optional[List[List[float]]] = None,
        algo: Optional[str] = None,
        model_version: Optional[str] = None,
        geom_vector: Optional[List[float]] = None,
        geom_poses: Optional[List[List[float]]] = None,
        geom_algo: Optional[str] = None,
    ):
        """
        Set the primary vector and multi-angle pose gallery with strict L2 normalization
        and cryptographic HMAC-SHA256 integrity hash bound to this profile's owner.
        """
        resolved_algo = algo or ("arcface_512d" if len(vec) >= 256 else "legacy_128d")
        should_normalize = resolved_algo in ("sface_128d", "arcface_512d", "geom_v2_128d")

        if should_normalize:
            clean_vec = l2_normalize(vec)
        else:
            ok, reason = validate_embedding_vector(vec)
            if not ok:
                raise ValueError(f"Invalid face embedding vector: {reason}")
            clean_vec = [round(float(x), 6) for x in vec]

        self.encoding = clean_vec

        if pose_vectors and len(pose_vectors) > 0:
            clean_poses = [
                l2_normalize(p) if should_normalize else [round(float(x), 6) for x in p]
                for p in pose_vectors
                if p and len(p) == len(clean_vec)
            ]
            if not clean_poses:
                clean_poses = [clean_vec]
        else:
            clean_poses = [clean_vec]

        integrity_hash = _compute_embedding_hmac(
            user_id=self.user_id,
            employee_id=self.employee_id,
            algo=resolved_algo,
            primary=clean_vec,
            poses=clean_poses,
        )

        resolved_model_version = model_version or (
            "insightface_buffalo_l_w600k_r50" if resolved_algo == "arcface_512d"
            else "opencv_yunet2023_sface2021" if resolved_algo == "sface_128d"
            else resolved_algo
        )

        payload_json: Dict[str, Any] = {
            "primary": clean_vec,
            "poses": clean_poses,
            "dim": len(clean_vec),
            "poses_count": len(clean_poses),
            "algo": resolved_algo,
            "algorithm": resolved_algo,
            "model_version": resolved_model_version,
            "normalized": should_normalize,
            "owner_user_id": self.user_id,
            "owner_employee_id": self.employee_id,
            "integrity_hash": integrity_hash,
            "version": 3,
        }

        # Never attach weak geometric fallback vectors onto deep CNN profiles
        if geom_vector and resolved_algo not in ("sface_128d", "arcface_512d"):
            clean_g = l2_normalize(geom_vector)
            payload_json["geom_primary"] = clean_g
            payload_json["geom_poses"] = (
                [l2_normalize(p) for p in geom_poses if p]
                if (geom_poses and len(geom_poses) > 0)
                else [clean_g]
            )
            payload_json["geom_algo"] = geom_algo or "geom_v2_128d"

        self.face_encoding_json = payload_json

        if len(clean_vec) == 512:
            if not _PG_VECTOR_CAPS.get("embedding_512_is_bytea"):
                self.embedding = clean_vec
            self.embedding_128 = None
        elif len(clean_vec) == 128 and resolved_algo == "sface_128d":
            self.embedding = None
            self.embedding_128 = clean_vec
        else:
            self.embedding = None
            self.embedding_128 = None

    def get_embedding_128(self) -> Optional[List[float]]:
        """Return 128D SFace embedding vector if available."""
        if self.embedding_128 is not None:
            if hasattr(self.embedding_128, "tolist"):
                return self.embedding_128.tolist()
            if isinstance(self.embedding_128, (list, tuple)):
                return [float(x) for x in self.embedding_128]
        return None

    def get_embedding_512(self) -> Optional[List[float]]:
        """Return 512D ArcFace embedding vector if available."""
        if self.embedding is not None:
            if hasattr(self.embedding, "tolist"):
                return self.embedding.tolist()
            if isinstance(self.embedding, (list, tuple)):
                return [float(x) for x in self.embedding]
        return None

    def set_embedding_512(self, vec: List[float]):
        """Set L2-normalized 512D ArcFace embedding vector for pgvector."""
        if vec and len(vec) == 512:
            self.embedding = l2_normalize(vec)

    def __repr__(self) -> str:
        return f"<FaceProfile(employee_id='{self.employee_id}', status='{self.status}')>"


def pgvector_ann_supported() -> bool:
    """Return True only when the live PostgreSQL server has the pgvector extension and vector columns."""
    return bool(_PG_VECTOR_CAPS.get("pgvector_installed"))


def ensure_face_vector_schema(target_engine: Any) -> Dict[str, Any]:
    """
    Idempotently ensure `face_profiles.embedding_128` exists (pgvector `vector(128)` when
    available, else `DOUBLE PRECISION[]` on PostgreSQL / `TEXT` on SQLite) and detect
    whether pgvector ANN `<=>` queries are supported on this database server.
    """
    if target_engine is None:
        return dict(_PG_VECTOR_CAPS)
    try:
        dialect_name = target_engine.dialect.name
        inspector = inspect(target_engine)
        if "face_profiles" not in inspector.get_table_names():
            return dict(_PG_VECTOR_CAPS)
        cols = {c["name"]: c for c in inspector.get_columns("face_profiles")}

        if dialect_name != "postgresql":
            if "embedding_128" not in cols:
                with target_engine.begin() as conn:
                    conn.execute(text("ALTER TABLE face_profiles ADD COLUMN embedding_128 TEXT;"))
            _PG_VECTOR_CAPS["embedding_128_ready"] = True
            return dict(_PG_VECTOR_CAPS)

        with target_engine.begin() as conn:
            has_avail = conn.execute(
                text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
            ).scalar()
            if has_avail:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))
                ext_active = True
            else:
                ext_active = bool(
                    conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).scalar()
                )

            col_types = {
                row[0]: row[1]
                for row in conn.execute(
                    text(
                        "SELECT column_name, udt_name FROM information_schema.columns "
                        "WHERE table_name = 'face_profiles'"
                    )
                ).fetchall()
            }

            if ext_active:
                if "embedding" not in col_types:
                    conn.execute(text("ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS embedding vector(512);"))
                    col_types["embedding"] = "vector"
                if "embedding_128" not in col_types:
                    conn.execute(text("ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS embedding_128 vector(128);"))
                    col_types["embedding_128"] = "vector"
                if col_types.get("embedding") == "vector":
                    conn.execute(
                        text(
                            "CREATE INDEX IF NOT EXISTS idx_face_embedding_hnsw "
                            "ON face_profiles USING hnsw (embedding vector_cosine_ops) "
                            "WITH (m = 16, ef_construction = 64);"
                        )
                    )
                if col_types.get("embedding_128") == "vector":
                    conn.execute(
                        text(
                            "CREATE INDEX IF NOT EXISTS idx_face_embedding_128_hnsw "
                            "ON face_profiles USING hnsw (embedding_128 vector_cosine_ops) "
                            "WITH (m = 16, ef_construction = 64);"
                        )
                    )
                _PG_VECTOR_CAPS["pgvector_installed"] = (
                    col_types.get("embedding") == "vector" and col_types.get("embedding_128") == "vector"
                )
            else:
                if "embedding_128" not in col_types:
                    conn.execute(
                        text("ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS embedding_128 DOUBLE PRECISION[];")
                    )
                    col_types["embedding_128"] = "_float8"
                _PG_VECTOR_CAPS["pgvector_installed"] = False

            _PG_VECTOR_CAPS["embedding_512_is_bytea"] = col_types.get("embedding") == "bytea"
            _PG_VECTOR_CAPS["embedding_128_ready"] = "embedding_128" in col_types
    except Exception as exc:
        logger.warning(f"Face vector schema check warning: {exc}")
    return dict(_PG_VECTOR_CAPS)
