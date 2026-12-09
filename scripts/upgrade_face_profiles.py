"""
Upgrade existing ACTIVE FaceProfile rows in PostgreSQL from legacy 128D geometry
to OpenCV YuNet + SFace Deep CNN (or InsightFace 512D) embeddings using stored photos,
preserving any secondary geometry vectors and printing pairwise separation diagnostics.
"""
from __future__ import annotations

import base64
from pathlib import Path
import sys
from typing import Dict, List

import cv2
import numpy as np

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
AI_DIR = ROOT_DIR / "ai-service"

sys.path.insert(0, str(BACKEND_DIR))

from app.core.utils import compute_face_similarity  # noqa: E402
from app.database.session import SessionLocal  # noqa: E402
from app.models.face import FaceProfile  # noqa: E402
from app.models.user import User  # noqa: E402


def _decode_data_url(photo_url: str) -> np.ndarray | None:
    if not photo_url:
        return None
    raw_b64 = photo_url.split(",", 1)[1] if "," in photo_url else photo_url
    try:
        img_bytes = base64.b64decode(raw_b64)
        arr = np.frombuffer(img_bytes, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception:
        return None


def main() -> int:
    # Load AI FaceService safely in isolation
    saved_app_mods = {k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")}
    for k in list(saved_app_mods.keys()):
        sys.modules.pop(k, None)
    sys.path.insert(0, str(AI_DIR))
    try:
        from app.services.face_service import face_service as ai_face_service
        ai_face_service.load_models(str(AI_DIR / "models"))
        if not ai_face_service.is_loaded:
            print("ERROR: AI FaceService models failed to load.")
            return 1
        engine_name = ai_face_service.engine_name
        extract_fn = ai_face_service.detect_faces
    finally:
        if str(AI_DIR) in sys.path:
            sys.path.remove(str(AI_DIR))
        for k in list(sys.modules.keys()):
            if k == "app" or k.startswith("app."):
                sys.modules.pop(k, None)
        sys.modules.update(saved_app_mods)

    db = SessionLocal()
    upgraded_vectors: Dict[str, List[float]] = {}
    try:
        profiles = db.query(FaceProfile).filter(FaceProfile.status == "ACTIVE").all()
        print(f"Found {len(profiles)} ACTIVE face profile(s). Using AI engine: {engine_name}")
        upgraded = 0

        for prof in profiles:
            user = db.query(User).filter((User.id == prof.user_id) | (User.employee_id == prof.employee_id)).first()
            name = user.full_name if user else prof.employee_id
            photo = prof.master_photo_url or ""
            if not (photo.startswith("data:image") or len(photo) > 200):
                print(f"  - SKIP {prof.employee_id} ({name}): no embedded photo")
                continue

            img = _decode_data_url(photo)
            if img is None:
                print(f"  - SKIP {prof.employee_id} ({name}): could not decode image")
                continue

            faces = extract_fn(img)
            if not faces:
                print(f"  - SKIP {prof.employee_id} ({name}): no face detected in master_photo_url")
                continue

            best = max(faces, key=lambda f: f["det_score"])
            emb = best["embedding"]
            emb_list = emb.tolist() if hasattr(emb, "tolist") else list(emb)
            old_vec = prof.get_encoding_vector()
            old_algo = prof.get_algorithm() if hasattr(prof, "get_algorithm") else "legacy_128d"
            keep_geom = old_vec if old_algo not in ("sface_128d", "arcface_512d") else None

            prof.set_encoding_vector(
                emb_list,
                pose_vectors=[emb_list],
                algo=engine_name,
                geom_vector=keep_geom,
                geom_poses=[keep_geom] if keep_geom else None,
                geom_algo=old_algo if keep_geom else None,
            )
            upgraded += 1
            upgraded_vectors[prof.employee_id] = emb_list
            print(
                f"  - UPGRADED {prof.employee_id} ({name}): algo={engine_name}, "
                f"dim={len(emb_list)}, det_score={best['det_score']:.3f}"
            )

        if upgraded > 0:
            db.commit()
            print(f"Committed {upgraded} upgraded profile(s) to PostgreSQL.")

        eids = list(upgraded_vectors.keys())
        if len(eids) >= 2:
            print("\nPairwise cosine similarity after upgrade:")
            for i in range(len(eids)):
                for j in range(i + 1, len(eids)):
                    sim = compute_face_similarity(
                        upgraded_vectors[eids[i]],
                        upgraded_vectors[eids[j]],
                        algo_a=engine_name,
                        algo_b=engine_name,
                    )
                    print(f"  {eids[i]} vs {eids[j]} -> sim={sim:.4f}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
