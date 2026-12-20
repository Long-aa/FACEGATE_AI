"""Shared utility helpers for FaceGate AI backend services."""
from __future__ import annotations

from datetime import timedelta, timezone
import ipaddress
import math
import socket
from typing import Any, List, Optional, Tuple
from urllib.parse import urlparse

VIETNAM_TIMEZONE = timezone(timedelta(hours=7))
VECTOR_DIMENSION_BOUNDARY = 256

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: Any) -> str:
    """Escape formula-injection prefixes so exported CSV cells stay safe in Excel/Sheets."""
    text = "" if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return f"'{text}"
    return text


def validate_embedding_vector(
    vec: Any,
    expected_dim: Optional[int] = None,
    min_dim: int = 16,
) -> Tuple[bool, str]:
    """Validate that a biometric vector is a finite, non-zero float sequence of valid dimension."""
    if not isinstance(vec, (list, tuple)) or len(vec) < min_dim:
        return False, "INVALID_VECTOR_LENGTH"
    if expected_dim is not None and len(vec) != expected_dim:
        return False, f"DIMENSION_MISMATCH_{len(vec)}_VS_{expected_dim}"
    sq_sum = 0.0
    for val in vec:
        if not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            return False, "NON_FINITE_VALUE"
        fv = float(val)
        sq_sum += fv * fv
    if sq_sum <= 1e-12:
        return False, "ZERO_NORM_VECTOR"
    return True, "OK"


def l2_normalize(vec: List[float], precision: int = 6) -> List[float]:
    """Strictly L2-normalize a vector to unit norm (||v||_2 == 1.0)."""
    clean = [float(x) for x in vec]
    if not clean or not all(math.isfinite(x) for x in clean):
        raise ValueError("Cannot L2-normalize empty or non-finite vector")
    norm = math.sqrt(sum(x * x for x in clean))
    if norm <= 1e-12:
        raise ValueError("Cannot L2-normalize zero-norm vector")
    return [round(x / norm, precision) for x in clean]


def compute_l2_distance(vec_a: List[float], vec_b: List[float]) -> float:
    """Compute Euclidean (L2) distance between two L2-normalized vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return float("inf")
    try:
        na = l2_normalize(vec_a)
        nb = l2_normalize(vec_b)
    except ValueError:
        return float("inf")
    return round(math.sqrt(sum((a - b) ** 2 for a, b in zip(na, nb))), 6)


def cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Compute cosine similarity in [-1.0, 1.0] between two equal-length finite vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    norm_a_sq = 0.0
    norm_b_sq = 0.0
    for a, b in zip(vec_a, vec_b):
        fa = float(a)
        fb = float(b)
        if not (math.isfinite(fa) and math.isfinite(fb)):
            return 0.0
        dot += fa * fb
        norm_a_sq += fa * fa
        norm_b_sq += fb * fb
    if norm_a_sq <= 1e-12 or norm_b_sq <= 1e-12:
        return 0.0
    return max(-1.0, min(1.0, dot / (math.sqrt(norm_a_sq) * math.sqrt(norm_b_sq))))


def _is_deep_algo(algo: str) -> bool:
    return algo in ("sface_128d", "arcface_512d")


def compute_face_similarity(
    vec_a: List[float],
    vec_b: List[float],
    algo_a: str = "auto",
    algo_b: str = "auto",
) -> float:
    """
    Compute biometric similarity in [0.0, 1.0] with strict vector-space isolation
    and L2-normalized cosine similarity for ArcFace 512D, SFace 128D, Geom v2 128D, or legacy 128D.
    """
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0

    if algo_a != "auto" and algo_b != "auto":
        # Never mix incompatible feature spaces (e.g., Deep CNN SFace vs MediaPipe Geometry)
        if _is_deep_algo(algo_a) != _is_deep_algo(algo_b):
            return 0.0
        if algo_a in ("sface_128d", "arcface_512d"):
            if algo_a != algo_b:
                return 0.0
            return round(max(0.0, cosine_similarity(vec_a, vec_b)), 6)
        if algo_a == "geom_v2_128d" or algo_b == "geom_v2_128d":
            if algo_a != algo_b:
                return 0.0
            return round(max(0.0, cosine_similarity(vec_a, vec_b)), 4)

    deep_a = len(vec_a) >= VECTOR_DIMENSION_BOUNDARY
    deep_b = len(vec_b) >= VECTOR_DIMENSION_BOUNDARY
    if deep_a != deep_b:
        return 0.0

    if deep_a:
        return round(max(0.0, cosine_similarity(vec_a, vec_b)), 6)

    dist = math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(vec_a, vec_b)))
    if not math.isfinite(dist):
        return 0.0
    if dist <= 0.45:
        sim = 1.0 - (dist / 0.45) * 0.20
    elif dist <= 0.75:
        sim = 0.80 - ((dist - 0.45) / 0.30) * 0.30
    else:
        sim = max(0.0, 0.50 - ((dist - 0.75) / 0.75) * 0.50)
    return round(sim, 4)


def compute_cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Backward-compatible alias pointing to compute_face_similarity."""
    return compute_face_similarity(vec_a, vec_b)


def validate_safe_remote_url(raw_url: str) -> str:
    """Validate that a URL is public HTTP/HTTPS and does not resolve to internal/private IPs."""
    parsed = urlparse((raw_url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL phải sử dụng giao thức http/https hợp lệ.")

    hostname = parsed.hostname.strip().lower()
    if hostname in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or hostname.endswith(".local"):
        raise ValueError("Không cho phép truy cập địa chỉ nội bộ (localhost/.local).")

    def _assert_public_ip(ip_obj: ipaddress._BaseAddress) -> None:
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError("Không cho phép truy cập dải IP nội bộ hoặc link-local.")

    try:
        ip_literal = ipaddress.ip_address(hostname)
        _assert_public_ip(ip_literal)
    except ValueError as literal_err:
        if "Không cho phép" in str(literal_err):
            raise
        try:
            addr_info = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        except socket.gaierror as dns_err:
            raise ValueError(f"Không thể phân giải tên miền '{hostname}'.") from dns_err
        if not addr_info:
            raise ValueError(f"Không tìm thấy địa chỉ IP cho '{hostname}'.")
        for _, _, _, _, sockaddr in addr_info:
            resolved_ip = ipaddress.ip_address(sockaddr[0])
            _assert_public_ip(resolved_ip)

    return raw_url.strip()


def validate_camera_stream_url(raw_url: str) -> str:
    """
    Validate IP/RTSP camera stream URLs against SSRF vectors (file://, loopback,
    cloud metadata link-local 169.254.0.0/16) while permitting enterprise LAN camera subnets.
    """
    cleaned = (raw_url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("rtsp", "rtsps", "http", "https") or not parsed.hostname:
        raise ValueError("URL camera phải sử dụng giao thức rtsp://, rtsps://, http:// hoặc https:// hợp lệ.")

    hostname = parsed.hostname.strip().lower()
    if hostname in {"localhost", "127.0.0.1", "0.0.0.0", "::1", "metadata.google.internal"}:
        raise ValueError("Không cho phép URL camera trỏ tới loopback hoặc metadata service.")

    def _assert_safe_camera_ip(ip_obj: ipaddress._BaseAddress) -> None:
        if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            raise ValueError("Không cho phép URL camera trỏ tới địa chỉ loopback, link-local (169.254.x.x) hoặc multicast.")

    try:
        _assert_safe_camera_ip(ipaddress.ip_address(hostname))
    except ValueError as exc:
        if "Không cho phép" in str(exc):
            raise
        try:
            infos = socket.getaddrinfo(hostname, parsed.port or 554)
            for info in infos:
                _assert_safe_camera_ip(ipaddress.ip_address(info[4][0]))
        except socket.gaierror:
            pass
    return cleaned
