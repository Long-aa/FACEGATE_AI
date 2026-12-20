"""
Re-sign all existing FaceProfile biometric integrity hashes using the configured
BIOMETRIC_INTEGRITY_KEY (or fallback SECRET_KEY) so JWT SECRET_KEY rotation
never breaks biometric verification.
"""
from __future__ import annotations

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy.orm.attributes import flag_modified  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.database.session import SessionLocal  # noqa: E402
from app.models.face import FaceProfile, _compute_embedding_hmac  # noqa: E402


def resign_all_profiles() -> int:
    db = SessionLocal()
    updated = 0
    try:
        profiles = db.query(FaceProfile).all()
        for prof in profiles:
            vec = prof.get_encoding_vector()
            if not vec or not isinstance(prof.face_encoding_json, dict):
                continue
            algo = prof.get_algorithm()
            poses = prof.get_pose_vectors()
            new_hash = _compute_embedding_hmac(
                user_id=prof.face_encoding_json.get("owner_user_id") or prof.user_id,
                employee_id=prof.face_encoding_json.get("owner_employee_id") or prof.employee_id,
                algo=algo,
                primary=vec,
                poses=poses,
            )
            if prof.face_encoding_json.get("integrity_hash") != new_hash:
                prof.face_encoding_json["integrity_hash"] = new_hash
                flag_modified(prof, "face_encoding_json")
                updated += 1
        db.commit()
        key_source = "BIOMETRIC_INTEGRITY_KEY" if settings.BIOMETRIC_INTEGRITY_KEY else "SECRET_KEY"
        print(f"Re-signed {updated} of {len(profiles)} face profiles using {key_source}.")
        return updated
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    resign_all_profiles()
