"""
Backfill FaceProfile pgvector columns (`embedding` 512D and `embedding_128` 128D)
from stored vectors so HNSW ANN cosine search (<=>) covers all existing records.
"""
from __future__ import annotations

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.utils import l2_normalize  # noqa: E402
from app.database.session import SessionLocal  # noqa: E402
from app.models.face import FaceProfile  # noqa: E402


def backfill_pgvector() -> int:
    db = SessionLocal()
    updated = 0
    try:
        profiles = db.query(FaceProfile).all()
        for prof in profiles:
            vec = prof.get_encoding_vector()
            if not vec:
                continue
            algo = prof.get_algorithm()
            if len(vec) == 512 and prof.embedding is None:
                prof.embedding = l2_normalize(vec)
                updated += 1
            elif len(vec) == 128 and algo == "sface_128d" and prof.embedding_128 is None:
                prof.embedding_128 = l2_normalize(vec)
                updated += 1
        db.commit()
        print(f"Backfilled pgvector columns for {updated} of {len(profiles)} face profiles.")
        return updated
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    backfill_pgvector()
