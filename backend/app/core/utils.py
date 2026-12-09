"""Shared utility helpers for FaceGate AI backend services."""
from __future__ import annotations

from datetime import timedelta, timezone
import ipaddress
import math
import socket
from typing import Any, List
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


def cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Compute raw cosine similarity in [-1.0, 1.0] between two equal-length vectors."""
    if not vec_a or not vec_b:
        return 0.0
    min_len = min(len(vec_a), len(vec_b))
    if min_len == 0:
        return 0.0
    dot = sum(vec_a[i] * vec_b[i] for i in range(min_len))
    norm_a = math.sqrt(sum(vec_a[i] * vec_a[i] for i in range(min_len)))
    norm_b = math.sqrt(sum(vec_b[i] * vec_b[i] for i in range(min_len)))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


def _is_deep_algo(algo: str) -> bool:
    return algo in ("sface_128d", "arcface_512d")


def compute_face_similarity(
    vec_a: List[float],
    vec_b: List[float],
    algo_a: str = "auto",
    algo_b: str = "auto",
) -> float:
    """Compute biometric similarity in [0.0, 1.0] across ArcFace 512D, SFace 128D, Geom v2 128D, or legacy 128D."""
    if not vec_a or not vec_b:
        return 0.0

    min_len = min(len(vec_a), len(vec_b))
    if min_len == 0:
        return 0.0

    if algo_a != "auto" and algo_b != "auto":
        # Never mix incompatible feature spaces (e.g., Deep CNN SFace vs MediaPipe Geometry)
        if _is_deep_algo(algo_a) != _is_deep_algo(algo_b):
            return 0.0
        if algo_a in ("sface_128d", "arcface_512d"):
            return max(0.0, cosine_similarity(vec_a, vec_b))
        if algo_a == "geom_v2_128d" or algo_b == "geom_v2_128d":
            if algo_a != algo_b:
                return 0.0
            cos = max(0.0, cosine_similarity(vec_a, vec_b))
            return round(cos, 4)

    deep_a = len(vec_a) >= VECTOR_DIMENSION_BOUNDARY
    deep_b = len(vec_b) >= VECTOR_DIMENSION_BOUNDARY
    if deep_a != deep_b:
        return 0.0

    if deep_a:
        return max(0.0, cosine_similarity(vec_a, vec_b))

    dist = math.sqrt(sum((vec_a[i] - vec_b[i]) ** 2 for i in range(min_len)))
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
