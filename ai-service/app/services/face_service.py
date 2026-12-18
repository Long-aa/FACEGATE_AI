"""
FaceService: Dual-engine Deep Face Detection & Recognition with Explicit Model Versioning.

Engine selection (controlled via FACE_ENGINE env var: auto | arcface_512d | sface_128d):
- Priority 1 (when FACE_ENGINE in ("auto", "arcface_512d") and InsightFace buffalo_l installed):
  SCRFD + ArcFace 512D (`arcface_512d`, model_version=`insightface_buffalo_l_w600k_r50`)
- Priority 2 (OpenCV Zoo Native ONNX YuNet + SFace 128D):
  YuNet + SFace 128D (`sface_128d`, model_version=`opencv_yunet2023_sface2021`)

Security Invariants:
- Strict 5-point landmark face alignment before embedding extraction.
- Strict L2 normalization (||v||_2 == 1.0) on every returned vector.
- Explicit model_version, algorithm, and embedding_dim metadata attached to every pipeline result.
- NEVER silently mixes or compares embeddings across different algorithms/dimensions.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any, Dict, List, Optional

import cv2
import numpy as np

logger = logging.getLogger(__name__)


class FaceService:
    def __init__(self) -> None:
        self._app = None
        self._yunet = None
        self._sface = None
        self._loaded = False
        self._engine_name = "none"
        self._model_version = "none"
        self._embedding_dim = 0
        self._cv_lock = threading.Lock()

    def load_models(self, models_dir: str = "models") -> None:
        """Load configured Deep CNN face engine without silent mid-flight switching."""
        os.makedirs(models_dir, exist_ok=True)
        preferred = (os.getenv("FACE_ENGINE") or "auto").strip().lower()

        # 1. Try InsightFace buffalo_l (SCRFD + 512D ArcFace) when requested or in auto mode
        if preferred in ("auto", "arcface", "arcface_512d", "buffalo_l"):
            try:
                from insightface.app import FaceAnalysis  # type: ignore[import-untyped]

                self._app = FaceAnalysis(
                    name="buffalo_l",
                    root=models_dir,
                    providers=["CPUExecutionProvider"],
                )
                self._app.prepare(ctx_id=-1, det_size=(640, 640))
                self._loaded = True
                self._engine_name = "arcface_512d"
                self._model_version = "insightface_buffalo_l_w600k_r50"
                self._embedding_dim = 512
                logger.info("InsightFace buffalo_l loaded (arcface_512d / %s)", self._model_version)
                return
            except Exception as e:
                if preferred in ("arcface", "arcface_512d", "buffalo_l"):
                    logger.error("Explicit FACE_ENGINE=%s failed to load: %s (no silent fallback)", preferred, e)
                    self._loaded = False
                    self._engine_name = "none"
                    self._model_version = "none"
                    self._embedding_dim = 0
                    return
                logger.info("InsightFace unavailable (%s); loading OpenCV YuNet + SFace ONNX...", e)

        # 2. OpenCV Native YuNet + SFace ONNX (128D deep CNN embedding)
        yunet_path = os.path.join(models_dir, "opencv_face", "face_detection_yunet_2023mar.onnx")
        sface_path = os.path.join(models_dir, "opencv_face", "face_recognition_sface_2021dec.onnx")
        if os.path.exists(yunet_path) and os.path.exists(sface_path):
            try:
                self._yunet = cv2.FaceDetectorYN.create(yunet_path, "", (320, 320), 0.55, 0.3, 5000)
                self._sface = cv2.FaceRecognizerSF.create(sface_path, "")
                self._loaded = True
                self._engine_name = "sface_128d"
                self._model_version = "opencv_yunet2023_sface2021"
                self._embedding_dim = 128
                logger.info("OpenCV YuNet + SFace ONNX loaded (sface_128d / %s)", self._model_version)
                return
            except Exception as cv_err:
                logger.warning("OpenCV YuNet/SFace load failed: %s", cv_err)

        self._loaded = False
        self._engine_name = "none"
        self._model_version = "none"
        self._embedding_dim = 0
        logger.warning("No Deep CNN face model available; AI service fail-closed.")

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    @property
    def engine_name(self) -> str:
        return self._engine_name

    @property
    def model_version(self) -> str:
        return self._model_version

    @property
    def embedding_dim(self) -> int:
        return self._embedding_dim

    @staticmethod
    def _l2_normalize(emb: np.ndarray) -> Optional[np.ndarray]:
        """Validate finite embedding values and strictly L2-normalize to unit length."""
        arr = np.asarray(emb, dtype=np.float32).flatten()
        if arr.size == 0 or not np.isfinite(arr).all():
            return None
        norm = float(np.linalg.norm(arr))
        if norm <= 1e-8:
            return None
        return (arr / norm).astype(np.float32)

    def detect_faces_only(self, image: np.ndarray) -> List[Dict[str, Any]]:
        """
        Stage 1-2: Detect faces and 5-point alignment landmarks BEFORE anti-spoofing and embedding.
        """
        if not self._loaded:
            raise RuntimeError("Face recognition models not loaded")

        if self._engine_name == "arcface_512d" and self._app is not None:
            faces = self._app.get(image)
            result: List[Dict[str, Any]] = []
            for face in faces:
                emb = self._l2_normalize(face.embedding) if face.embedding is not None else None
                result.append({
                    "bbox": face.bbox.tolist(),
                    "kps": face.kps.tolist() if face.kps is not None else None,
                    "det_score": float(face.det_score) if face.det_score is not None else 0.0,
                    "embedding": emb,
                    "_raw_row": None,
                })
            return result

        if self._yunet is None or self._sface is None:
            raise RuntimeError("OpenCV YuNet/SFace models not initialized")

        h, w = image.shape[:2]
        if h <= 0 or w <= 0:
            return []

        max_dim = 640
        scale = min(1.0, max_dim / float(max(h, w)))
        det_img = cv2.resize(image, (max(1, int(w * scale)), max(1, int(h * scale)))) if scale < 1.0 else image
        dh, dw = det_img.shape[:2]

        with self._cv_lock:
            self._yunet.setInputSize((dw, dh))
            _, raw_faces = self._yunet.detect(det_img)

        if raw_faces is None or len(raw_faces) == 0:
            return []

        result = []
        inv_scale = 1.0 / scale
        for row in raw_faces:
            scaled_row = row.copy()
            if scale < 1.0:
                scaled_row[0:4] = row[0:4] * inv_scale
                scaled_row[4:14] = row[4:14] * inv_scale

            x1, y1, bw, bh = [float(v) for v in scaled_row[0:4]]
            kps = [
                [float(scaled_row[4]), float(scaled_row[5])],
                [float(scaled_row[6]), float(scaled_row[7])],
                [float(scaled_row[8]), float(scaled_row[9])],
                [float(scaled_row[10]), float(scaled_row[11])],
                [float(scaled_row[12]), float(scaled_row[13])],
            ]
            result.append({
                "bbox": [x1, y1, x1 + bw, y1 + bh],
                "kps": kps,
                "det_score": float(scaled_row[14]),
                "embedding": None,
                "_raw_row": scaled_row,
            })

        return result

    def extract_embedding_for_face(self, image: np.ndarray, face_dict: Dict[str, Any]) -> Optional[np.ndarray]:
        """Stage 5: Perform 5-point landmark alignment and extract L2-normalized deep embedding."""
        if face_dict.get("embedding") is not None:
            return self._l2_normalize(face_dict["embedding"])

        raw_row = face_dict.get("_raw_row")
        if raw_row is None or self._sface is None:
            return None

        with self._cv_lock:
            aligned = self._sface.alignCrop(image, raw_row)
            feat = self._sface.feature(aligned)

        return self._l2_normalize(feat)

    def detect_faces(self, image: np.ndarray) -> List[Dict[str, Any]]:
        """Detect faces and extract L2-normalized deep embeddings."""
        detected = self.detect_faces_only(image)
        result: List[Dict[str, Any]] = []
        for face in detected:
            emb = self.extract_embedding_for_face(image, face)
            result.append({
                "bbox": face["bbox"],
                "kps": face["kps"],
                "det_score": face["det_score"],
                "embedding": emb,
            })
        return result

    def extract_embedding(self, image: np.ndarray) -> Optional[np.ndarray]:
        """Extract normalized deep embedding from the highest-confidence face in image."""
        faces = self.detect_faces(image)
        if not faces:
            return None
        best = max(faces, key=lambda f: f["det_score"])
        return best["embedding"]

    def get_face_count(self, image: np.ndarray) -> int:
        faces = self.detect_faces_only(image)
        return len(faces)


# Singleton instance
face_service = FaceService()
