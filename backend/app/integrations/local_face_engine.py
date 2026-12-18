"""
Local fail-safe OpenCV YuNet + SFace + MiniFASNetV2/V1SE Ensemble & 3-State PAD engine inside Backend.
Used ONLY when external AI Microservice (:8001) is unreachable so real Deep CNN embeddings
and Deep Learning + Multi-Signal Presentation Attack Detection (PAD) continue operating
with identical semantics and without ever falling back to weak geometric landmarks.
Fails closed if ONNX model weights are absent.
"""
from __future__ import annotations

import base64
import logging
import math
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional, Tuple

try:
    import cv2  # type: ignore[import-untyped]
    import numpy as np
    _CV2_AVAILABLE = True
except ImportError:
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]
    _CV2_AVAILABLE = False

try:
    import onnxruntime as ort  # type: ignore[import-untyped]
    _ORT_AVAILABLE = True
except ImportError:
    ort = None  # type: ignore[assignment]
    _ORT_AVAILABLE = False

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_MODELS_DIR = _PROJECT_ROOT / "ai-service" / "models"


def _decode_b64_image(image_base64: str) -> Optional[Any]:
    if not _CV2_AVAILABLE or not image_base64:
        return None
    raw = image_base64.split(",", 1)[1] if "," in image_base64 else image_base64
    try:
        img_bytes = base64.b64decode(raw)
        arr = np.frombuffer(img_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        return img if (img is not None and img.size > 0) else None
    except Exception:
        return None


def _softmax(logits: Any) -> Any:
    arr = np.asarray(logits, dtype=np.float64).flatten()
    if arr.size == 0:
        return arr
    exps = np.exp(arr - np.max(arr))
    total = float(np.sum(exps))
    return exps / total if total > 0 else np.zeros_like(arr)


def _crop_minivision(full_image: Any, bbox: List[float], scale: float, out_w: int = 80, out_h: int = 80) -> Any:
    src_h, src_w = full_image.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in bbox[:4]]
    box_w = max(1.0, x2 - x1)
    box_h = max(1.0, y2 - y1)
    eff_scale = min((src_h - 1.0) / box_h, min((src_w - 1.0) / box_w, scale))
    new_w = box_w * eff_scale
    new_h = box_h * eff_scale
    cx = x1 + box_w * 0.5
    cy = y1 + box_h * 0.5
    lx = cx - new_w * 0.5
    ty = cy - new_h * 0.5
    rx = cx + new_w * 0.5
    by = cy + new_h * 0.5
    if lx < 0:
        rx -= lx
        lx = 0.0
    if ty < 0:
        by -= ty
        ty = 0.0
    if rx > src_w - 1:
        lx -= rx - (src_w - 1)
        rx = float(src_w - 1)
    if by > src_h - 1:
        ty -= by - (src_h - 1)
        by = float(src_h - 1)
    patch = full_image[max(0, int(ty)):min(src_h, int(by) + 1), max(0, int(lx)):min(src_w, int(rx) + 1)]
    if patch.size == 0:
        patch = full_image
    return cv2.resize(patch, (out_w, out_h))


class LocalFaceEngine:
    """Thread-safe local OpenCV YuNet + SFace + MiniFASNetV2/V1SE 3-State PAD fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._init_attempted = False
        self._loaded = False
        self._yunet: Any = None
        self._sface: Any = None
        self._pad_models: List[Tuple[str, float, Any]] = []

    def _ensure_loaded(self) -> bool:
        if not _CV2_AVAILABLE:
            return False
        if self._init_attempted:
            return self._loaded
        with self._lock:
            if self._init_attempted:
                return self._loaded
            self._init_attempted = True
            yunet_path = _DEFAULT_MODELS_DIR / "opencv_face" / "face_detection_yunet_2023mar.onnx"
            sface_path = _DEFAULT_MODELS_DIR / "opencv_face" / "face_recognition_sface_2021dec.onnx"
            if yunet_path.exists() and sface_path.exists():
                try:
                    self._yunet = cv2.FaceDetectorYN.create(str(yunet_path), "", (320, 320), 0.55, 0.3, 5000)
                    self._sface = cv2.FaceRecognizerSF.create(str(sface_path), "")
                    self._loaded = True
                    logger.info("Local fail-safe OpenCV YuNet + SFace engine loaded (sface_128d).")
                except Exception as exc:
                    logger.warning("Local fail-safe face engine unavailable: %s", exc)
                    self._loaded = False
            else:
                logger.info("Local fail-safe ONNX models not found at %s", _DEFAULT_MODELS_DIR)
                self._loaded = False

            if self._loaded and _ORT_AVAILABLE:
                pad_candidates = [
                    ("MiniFASNetV2_2.7", 2.7, _DEFAULT_MODELS_DIR / "minifasnet" / "2.7_80x80_MiniFASNetV2.onnx"),
                    ("MiniFASNetV1SE_4.0", 4.0, _DEFAULT_MODELS_DIR / "minifasnet" / "4_0_0_80x80_MiniFASNetV1SE.onnx"),
                ]
                for name, scale, path in pad_candidates:
                    if path.exists():
                        try:
                            sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
                            self._pad_models.append((name, scale, sess))
                        except Exception as exc:
                            logger.warning("Local PAD ONNX %s load failed: %s", name, exc)
                if self._pad_models:
                    logger.info("Local MiniFASNet PAD ensemble loaded (%s).", ", ".join(m[0] for m in self._pad_models))
        return self._loaded

    @property
    def is_ready(self) -> bool:
        return self._ensure_loaded()

    @staticmethod
    def _check_quality(image: Any, bbox: List[float], kps: List[List[float]]) -> Tuple[float, List[str]]:
        issues: List[str] = []
        score = 1.0
        x1, y1, x2, y2 = int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])
        bw = max(0, x2 - x1)
        bh = max(0, y2 - y1)
        if bw < 64 or bh < 64:
            issues.append("FACE_TOO_SMALL")
            score -= 0.35
        h, w = image.shape[:2]
        roi = image[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
        if roi.size == 0:
            return 0.0, ["EMPTY_ROI"]

        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if len(roi.shape) == 3 else roi
        mean_luma = float(np.mean(gray))
        if mean_luma < 40.0:
            issues.append("TOO_DARK")
            score -= 0.30
        elif mean_luma > 230.0:
            issues.append("OVEREXPOSED")
            score -= 0.25

        lap_var = float(cv2.Laplacian(cv2.resize(gray, (128, 128)), cv2.CV_64F).var())
        if lap_var < 22.0:
            issues.append("TOO_BLURRY")
            score -= 0.30

        if len(kps) >= 3:
            lx, ly = float(kps[0][0]), float(kps[0][1])
            rx, ry = float(kps[1][0]), float(kps[1][1])
            nx = float(kps[2][0])
            eye_span = abs(rx - lx)
            if eye_span > 1e-3:
                asym = abs(abs(nx - lx) - abs(rx - nx)) / eye_span
                if asym > 0.58:
                    issues.append("EXTREME_POSE")
                    score -= 0.25
                roll_deg = abs(math.degrees(math.atan2(ry - ly, rx - lx)))
                if roll_deg > 22.0:
                    issues.append("HEAD_TILTED")
                    score -= 0.20

        return round(max(0.0, min(1.0, score)), 4), issues

    def _run_minifasnet(self, image: Any, bbox: List[float]) -> Optional[float]:
        if not self._pad_models:
            return None
        probs_accum = np.zeros(3, dtype=np.float64)
        valid = 0
        for _, scale, sess in self._pad_models:
            try:
                patch = _crop_minivision(image, bbox, scale, 80, 80)
                inp = np.expand_dims(np.transpose(patch.astype(np.float32), (2, 0, 1)), 0)
                with self._lock:
                    raw = sess.run(None, {sess.get_inputs()[0].name: inp})[0][0]
                probs = _softmax(raw)
                if probs.size >= 3:
                    probs_accum += probs[:3]
                    valid += 1
            except Exception:
                continue
        if valid == 0:
            return None
        return round(float((probs_accum / float(valid))[1]), 4)

    def _check_multi_signal_pad(
        self,
        image: Any,
        bbox: List[float],
        extra_frames: Optional[List[Any]] = None,
        motion_metrics: Optional[Dict[str, Any]] = None,
        active_liveness_verified: Optional[bool] = None,
    ) -> Dict[str, Any]:
        h, w = image.shape[:2]
        x1 = max(0, int(bbox[0]) - 10)
        y1 = max(0, int(bbox[1]) - 10)
        x2 = min(w, int(bbox[2]) + 10)
        y2 = min(h, int(bbox[3]) + 10)
        face_roi = image[y1:y2, x1:x2]
        if face_roi.size == 0:
            return {
                "decision": "SPOOF",
                "is_real": False,
                "score": 0.0,
                "cnn_score": None,
                "temporal_score": 0.0,
                "reasons": ["EMPTY_FACE_ROI"],
                "mode": "fail_closed",
            }

        passive_reasons: List[str] = []
        gray = cv2.cvtColor(face_roi, cv2.COLOR_BGR2GRAY) if len(face_roi.shape) == 3 else face_roi
        gray_128 = cv2.resize(gray, (128, 128), interpolation=cv2.INTER_AREA)

        lap_raw = float(cv2.Laplacian(gray_128, cv2.CV_64F).var())
        lap_smooth = float(cv2.Laplacian(cv2.GaussianBlur(gray_128, (3, 3), 0), cv2.CV_64F).var())
        pixel_grid_ratio = lap_raw / max(lap_smooth, 1.0)

        # 2D Hann-windowed + axis-masked FFT
        win = np.outer(np.hanning(128), np.hanning(128)).astype(np.float32)
        g_zero = gray_128.astype(np.float32) - float(np.mean(gray_128))
        mag = np.abs(np.fft.fftshift(np.fft.fft2(g_zero * win)))
        yy, xx = np.ogrid[:128, :128]
        dist = np.sqrt((yy - 64) ** 2 + (xx - 64) ** 2)
        high_vals = mag[(dist >= 24) & (dist <= 60) & (np.abs(yy - 64) > 3) & (np.abs(xx - 64) > 3)]
        fft_peak = float(np.max(high_vals) / (np.median(high_vals) + 1e-6)) if high_vals.size > 0 else 0.0

        glare_ratio = 0.0
        color_flat = False
        screen_blue = False
        if len(face_roi.shape) == 3 and face_roi.shape[2] >= 3:
            roi_128 = cv2.resize(face_roi, (128, 128), interpolation=cv2.INTER_AREA)
            hsv = cv2.cvtColor(roi_128, cv2.COLOR_BGR2HSV)
            glare_ratio = float(np.mean((hsv[:, :, 2] >= 245) & (hsv[:, :, 1] <= 30)))
            ycrcb = cv2.cvtColor(roi_128, cv2.COLOR_BGR2YCrCb)
            if (
                float(np.mean(hsv[:, :, 1])) < 9.0
                and float(np.std(hsv[:, :, 1])) < 6.5
                and float(np.std(ycrcb[:, :, 1])) < 3.2
                and float(np.std(ycrcb[:, :, 2])) < 3.2
            ):
                color_flat = True
            if (float(np.mean(roi_128[:, :, 0])) - float(np.mean(roi_128[:, :, 2]))) > 46.0 and float(np.mean(hsv[:, :, 2])) > 145.0:
                screen_blue = True

        g1 = cv2.GaussianBlur(gray_128.astype(np.float32), (3, 3), 0.8)
        g2 = cv2.GaussianBlur(gray_128.astype(np.float32), (7, 7), 2.0)
        dog_std = float(np.std(g1 - g2))

        pad_score = 0.88 + min(0.10, lap_raw / 1500.0)
        if lap_raw < 14.0:
            passive_reasons.append("BLURRY_OR_LOW_RES_PRINT")
            pad_score -= 0.44
        if dog_std < 1.5 and lap_raw < 20.0:
            passive_reasons.append("FLAT_PAPER_TEXTURE")
            pad_score -= 0.36
        if fft_peak > 22.0:
            passive_reasons.append("MOIRE_SCREEN_PATTERN")
            pad_score -= 0.42
        if pixel_grid_ratio > 6.2 and lap_raw > 140.0 and fft_peak > 16.0:
            passive_reasons.append("SCREEN_PIXEL_GRID")
            pad_score -= 0.38
        if glare_ratio > 0.16:
            passive_reasons.append("SPECULAR_SCREEN_GLARE")
            pad_score -= 0.34
        if color_flat:
            passive_reasons.append("GRAYSCALE_OR_WASHED_PRINT")
            pad_score -= 0.44
        if screen_blue:
            passive_reasons.append("SCREEN_BACKLIGHT_CAST")
            pad_score -= 0.30
        pad_score = max(0.0, min(1.0, pad_score))

        # Deep Learning MiniFASNet Ensemble
        cnn_score = self._run_minifasnet(image, bbox)
        mode = "local_minifasnet_ensemble+pad_v3" if cnn_score is not None else "local_passive_pad_v3"

        # Multi-frame temporal analysis
        reasons = list(passive_reasons)
        temp_real = True
        temp_score = 0.85
        temp_reasons: List[str] = []
        has_temporal = bool(extra_frames)
        if extra_frames:
            rois = []
            for ef in extra_frames[:10]:
                if ef is None or ef.size == 0:
                    continue
                eh, ew = ef.shape[:2]
                er = ef[min(y1, eh - 1):min(y2, eh), min(x1, ew - 1):min(x2, ew)]
                if er.size == 0:
                    continue
                eg = cv2.cvtColor(er, cv2.COLOR_BGR2GRAY) if len(er.shape) == 3 else er
                rois.append(cv2.resize(eg, (96, 96), interpolation=cv2.INTER_AREA).astype(np.float32))
            rois.append(cv2.resize(gray, (96, 96), interpolation=cv2.INTER_AREA).astype(np.float32))
            if len(rois) >= 2:
                mode = f"{mode}+temporal"
                diffs = [float(np.mean(np.abs(rois[i] - rois[i - 1]))) for i in range(1, len(rois))]
                max_d = max(diffs)
                mean_d = sum(diffs) / len(diffs)
                if max_d < 0.35:
                    temp_real = False
                    temp_score = 0.15
                    temp_reasons.append("STATIC_FROZEN_FRAME_REPLAY")
                elif len(diffs) >= 3 and mean_d < 0.55 and max_d < 0.75:
                    temp_real = False
                    temp_score = 0.42
                    temp_reasons.append("LOW_TEMPORAL_LIVENESS_MOTION")
                else:
                    temp_score = min(1.0, 0.70 + min(0.30, mean_d / 10.0))
                reasons.extend(temp_reasons)

        motion_score: Optional[float] = None
        if isinstance(motion_metrics, dict) and int(motion_metrics.get("frame_count") or 0) >= 6:
            pose_var = float(motion_metrics.get("pose_variance") or 0.0)
            expr_var = float(motion_metrics.get("expression_variance") or 0.0)
            rel_m = float(motion_metrics.get("relative_motion") or 0.0)
            if pose_var < 0.05 and expr_var < 0.001 and rel_m < 0.00025:
                motion_score = 0.20
                reasons.append("FROZEN_LANDMARK_SEQUENCE")
            else:
                motion_score = min(1.0, 0.60 + (0.20 if pose_var >= 0.6 else 0.0) + (0.20 if expr_var >= 0.008 else 0.0))

        is_frozen = "STATIC_FROZEN_FRAME_REPLAY" in temp_reasons
        p_cnt = len(passive_reasons)

        if cnn_score is not None:
            w_sum = 0.65 + 0.15 + (0.15 if has_temporal else 0.0) + (0.05 if motion_score is not None else 0.0)
            fused = (
                0.65 * cnn_score
                + 0.15 * pad_score
                + (0.15 * temp_score if has_temporal else 0.0)
                + (0.05 * motion_score if motion_score is not None else 0.0)
            ) / w_sum
            if cnn_score < 0.35:
                reasons.insert(0, "CNN_SPOOF_DETECTED")
                decision = "SPOOF"
                fused = min(fused, cnn_score)
            elif is_frozen and cnn_score < 0.88:
                decision = "SPOOF"
                fused = min(fused, temp_score)
            elif cnn_score < 0.58:
                if p_cnt >= 1 or not temp_real:
                    reasons.insert(0, "CNN_SPOOF_CORROBORATED")
                    decision = "SPOOF"
                    fused = min(fused, cnn_score)
                else:
                    reasons.append("PAD_UNCERTAIN_NEEDS_MORE_FRAMES")
                    decision = "UNCERTAIN"
            elif cnn_score < 0.75:
                if p_cnt >= 2 or is_frozen:
                    decision = "SPOOF"
                    fused = min(fused, pad_score, temp_score)
                elif active_liveness_verified is True or (temp_real and p_cnt == 0 and fused >= 0.72):
                    decision = "REAL"
                else:
                    reasons.append("PAD_UNCERTAIN_BORDERLINE")
                    decision = "UNCERTAIN"
            else:
                if is_frozen and (p_cnt >= 1 or (motion_score is not None and motion_score < 0.35)):
                    decision = "SPOOF"
                    fused = min(fused, temp_score)
                elif p_cnt >= 3:
                    decision = "SPOOF"
                    fused = min(fused, pad_score)
                elif is_frozen or p_cnt >= 2 or (motion_score is not None and motion_score < 0.30):
                    reasons.append("PAD_CONFLICTING_SIGNALS")
                    decision = "UNCERTAIN"
                    fused = min(fused, 0.58)
                else:
                    decision = "REAL"
                    reasons = []
        else:
            fused = (0.70 * pad_score + 0.30 * temp_score) if has_temporal else pad_score
            if is_frozen or p_cnt >= 2 or (p_cnt == 1 and pad_score < 0.50):
                decision = "SPOOF"
                fused = min(fused, pad_score, temp_score)
            elif p_cnt == 1 or not temp_real:
                decision = "UNCERTAIN"
                fused = min(fused, 0.58)
            elif fused >= 0.60:
                decision = "REAL"
                reasons = []
            else:
                decision = "UNCERTAIN"

        return {
            "decision": decision,
            "is_real": decision == "REAL",
            "score": round(max(0.0, min(1.0, fused)), 4),
            "cnn_score": cnn_score,
            "temporal_score": round(temp_score, 4),
            "reasons": reasons,
            "mode": mode,
        }

    def run_pipeline(
        self,
        image_base64: str,
        *,
        frames_base64: Optional[List[str]] = None,
        check_liveness: bool = True,
        min_det_score: float = 0.55,
        motion_metrics: Optional[Dict[str, Any]] = None,
        active_liveness_verified: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        """Execute full detection -> quality -> 3-state PAD -> SFace L2-normalized embedding locally."""
        if not self._ensure_loaded():
            return None

        img = _decode_b64_image(image_base64)
        if img is None:
            return None

        h, w = img.shape[:2]
        scale = min(1.0, 640.0 / float(max(h, w)))
        det_img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale)))) if scale < 1.0 else img
        dh, dw = det_img.shape[:2]

        with self._lock:
            self._yunet.setInputSize((dw, dh))
            _, raw_faces = self._yunet.detect(det_img)

        if raw_faces is None or len(raw_faces) == 0:
            return {
                "face_detected": False,
                "face_count": 0,
                "embedding": [],
                "embedding_dim": 128,
                "det_score": 0.0,
                "liveness_passed": False,
                "liveness_score": 0.0,
                "pad_decision": "UNCERTAIN",
                "cnn_liveness_score": None,
                "temporal_score": None,
                "spoof_reasons": [],
                "quality_score": 0.0,
                "quality_issues": ["NO_FACE_DETECTED"],
                "liveness_mode": "local_minifasnet_ensemble+pad_v3" if self._pad_models else "local_passive_pad_v3",
                "model": "sface_128d",
                "model_version": "opencv_yunet2023_sface2021",
            }

        inv_scale = 1.0 / scale
        parsed: List[Dict[str, Any]] = []
        for row in raw_faces:
            score = float(row[14])
            if score < min_det_score:
                continue
            srow = row.copy()
            if scale < 1.0:
                srow[0:4] = row[0:4] * inv_scale
                srow[4:14] = row[4:14] * inv_scale
            x1, y1, bw, bh = [float(v) for v in srow[0:4]]
            kps = [
                [float(srow[4]), float(srow[5])],
                [float(srow[6]), float(srow[7])],
                [float(srow[8]), float(srow[9])],
                [float(srow[10]), float(srow[11])],
                [float(srow[12]), float(srow[13])],
            ]
            parsed.append({"bbox": [x1, y1, x1 + bw, y1 + bh], "kps": kps, "det_score": score, "_row": srow})

        if not parsed:
            return {
                "face_detected": False,
                "face_count": 0,
                "embedding": [],
                "embedding_dim": 128,
                "det_score": 0.0,
                "liveness_passed": False,
                "liveness_score": 0.0,
                "pad_decision": "UNCERTAIN",
                "cnn_liveness_score": None,
                "temporal_score": None,
                "spoof_reasons": [],
                "quality_score": 0.0,
                "quality_issues": ["NO_FACE_DETECTED"],
                "liveness_mode": "local_minifasnet_ensemble+pad_v3" if self._pad_models else "local_passive_pad_v3",
                "model": "sface_128d",
                "model_version": "opencv_yunet2023_sface2021",
            }

        best = max(
            parsed,
            key=lambda f: max(1.0, (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1])) * f["det_score"],
        )
        quality_score, quality_issues = self._check_quality(img, best["bbox"], best["kps"])

        extra_imgs: List[Any] = []
        if frames_base64:
            for bf in frames_base64[:10]:
                dec = _decode_b64_image(bf)
                if dec is not None:
                    extra_imgs.append(dec)

        liveness_passed = True
        liveness_score = 1.0
        pad_decision = "REAL"
        cnn_liveness_score: Optional[float] = None
        temporal_score: Optional[float] = None
        spoof_reasons: List[str] = []
        liveness_mode = "disabled"

        if check_liveness:
            pad_res = self._check_multi_signal_pad(
                img,
                best["bbox"],
                extra_frames=extra_imgs if extra_imgs else None,
                motion_metrics=motion_metrics,
                active_liveness_verified=active_liveness_verified,
            )
            pad_decision = str(pad_res["decision"])
            liveness_passed = pad_decision == "REAL"
            liveness_score = float(pad_res["score"])
            cnn_liveness_score = pad_res.get("cnn_score")
            temporal_score = pad_res.get("temporal_score")
            spoof_reasons = list(pad_res.get("reasons") or [])
            liveness_mode = str(pad_res.get("mode") or "local_passive_pad_v3")
            if not liveness_passed:
                return {
                    "face_detected": True,
                    "face_count": len(parsed),
                    "embedding": [],
                    "embedding_dim": 0,
                    "det_score": best["det_score"],
                    "bbox": [round(float(v), 2) for v in best["bbox"]],
                    "liveness_passed": False,
                    "liveness_score": liveness_score,
                    "pad_decision": pad_decision,
                    "cnn_liveness_score": cnn_liveness_score,
                    "temporal_score": temporal_score,
                    "spoof_reasons": spoof_reasons,
                    "quality_score": quality_score,
                    "quality_issues": quality_issues,
                    "liveness_mode": liveness_mode,
                    "model": "sface_128d",
                    "model_version": "opencv_yunet2023_sface2021",
                }

        with self._lock:
            aligned = self._sface.alignCrop(img, best["_row"])
            feat = self._sface.feature(aligned)

        arr = np.asarray(feat, dtype=np.float32).flatten()
        norm = float(np.linalg.norm(arr))
        if norm <= 1e-8 or not np.isfinite(arr).all():
            emb_list: List[float] = []
        else:
            emb_list = (arr / norm).tolist()

        return {
            "face_detected": True,
            "face_count": len(parsed),
            "embedding": emb_list,
            "embedding_dim": len(emb_list),
            "det_score": best["det_score"],
            "bbox": [round(float(v), 2) for v in best["bbox"]],
            "liveness_passed": liveness_passed,
            "liveness_score": liveness_score,
            "pad_decision": pad_decision,
            "cnn_liveness_score": cnn_liveness_score,
            "temporal_score": temporal_score,
            "spoof_reasons": spoof_reasons,
            "quality_score": quality_score,
            "quality_issues": quality_issues,
            "liveness_mode": liveness_mode,
            "model": "sface_128d",
            "model_version": "opencv_yunet2023_sface2021",
        }


local_face_engine = LocalFaceEngine()
