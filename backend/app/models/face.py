"""
Face profile and embedding model for FaceGate AI.
"""
from datetime import datetime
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
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

try:
    from pgvector.sqlalchemy import Vector  # type: ignore[import-untyped, import-not-found]
    PGVECTOR_AVAILABLE = True
except (ImportError, ModuleNotFoundError):
    from sqlalchemy.types import UserDefinedType

    class Vector(UserDefinedType):  # type: ignore
        """Fallback UserDefinedType when pgvector package is not installed."""
        def __init__(self, dim: Optional[int] = None):
            self.dim = dim

        def get_col_spec(self, **kw: Any) -> str:
            return f"vector({self.dim})" if self.dim else "vector"

    PGVECTOR_AVAILABLE = False

from app.database.session import Base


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

    # pgvector 512-D ArcFace embedding (Phase 2)
    embedding: Mapped[Any] = mapped_column(Vector(512), nullable=True)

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
        """Return secondary MediaPipe geometry vector, poses, and algo tag if stored alongside deep CNN vector."""
        if isinstance(self.face_encoding_json, dict):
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
        """Return True if profile has valid encoding vector."""
        vec = self.get_encoding_vector()
        return bool(vec and len(vec) > 0)

    def set_encoding_vector(
        self,
        vec: List[float],
        pose_vectors: Optional[List[List[float]]] = None,
        algo: Optional[str] = None,
        geom_vector: Optional[List[float]] = None,
        geom_poses: Optional[List[List[float]]] = None,
        geom_algo: Optional[str] = None,
    ):
        """Set the primary vector, multi-angle pose gallery, and optional parallel geometry vectors."""
        clean_vec = [float(x) for x in vec]
        self.encoding = clean_vec
        resolved_algo = algo or ("arcface_512d" if len(clean_vec) >= 256 else "legacy_128d")
        clean_poses = (
            [[float(x) for x in p] for p in pose_vectors if p]
            if (pose_vectors and len(pose_vectors) > 0)
            else [clean_vec]
        )
        if algo or (pose_vectors and len(pose_vectors) > 0) or geom_vector:
            payload_json: Dict[str, Any] = {
                "primary": clean_vec,
                "poses": clean_poses,
                "dim": len(clean_vec),
                "poses_count": len(clean_poses),
                "algo": resolved_algo,
                "version": 2,
            }
            if geom_vector:
                clean_g = [float(x) for x in geom_vector]
                payload_json["geom_primary"] = clean_g
                payload_json["geom_poses"] = (
                    [[float(x) for x in p] for p in geom_poses if p]
                    if (geom_poses and len(geom_poses) > 0)
                    else [clean_g]
                )
                payload_json["geom_algo"] = geom_algo or "geom_v2_128d"
            self.face_encoding_json = payload_json
        else:
            self.face_encoding_json = clean_vec
        if len(clean_vec) == 512:
            self.embedding = clean_vec
        else:
            self.embedding = None

    def get_embedding_512(self) -> Optional[List[float]]:
        """Return 512D ArcFace embedding vector if available."""
        if self.embedding is not None:
            if hasattr(self.embedding, "tolist"):
                return self.embedding.tolist()
            if isinstance(self.embedding, (list, tuple)):
                return [float(x) for x in self.embedding]
        return None

    def set_embedding_512(self, vec: List[float]):
        """Set 512D ArcFace embedding vector for pgvector."""
        if vec and len(vec) == 512:
            self.embedding = [float(x) for x in vec]

    def __repr__(self) -> str:
        return f"<FaceProfile(employee_id='{self.employee_id}', status='{self.status}')>"
