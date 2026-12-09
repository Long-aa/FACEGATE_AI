"""
Dashboard API endpoints for FaceGate AI.

Provides aggregated KPI metrics, recent access logs, AI telemetry status,
and multi-range access analytics directly from the PostgreSQL database.
"""
from datetime import date, datetime, timedelta, timezone
from typing import Any, List, Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.security import require_permission
from app.core.utils import VIETNAM_TIMEZONE
from app.database.session import get_db
from app.models.access_log import AccessLog
from app.models.alert import Alert
from app.models.camera import Camera
from app.models.user import User
from app.schemas.common import (
    AccessLogOut,
    AiEngineStatusOut,
    DashboardAnalyticsOut,
    DashboardStatsOut,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_RECENT_LOGS_LIMIT = 10
TIMEZONE_OFFSET_HOURS = 7
VIETNAM_TIMEZONE = timezone(timedelta(hours=TIMEZONE_OFFSET_HOURS))

HOURLY_LABELS: List[str] = [
    "00:00", "03:00", "06:00", "08:00", "10:00",
    "13:00", "16:00", "19:00", "22:00",
]

DEFAULT_AI_MODEL_NAME = "ResNet-34 512D"
DEFAULT_AI_DETECTOR_NAME = "OpenCV dlib 68-landmarks"

router = APIRouter()


# ---------------------------------------------------------------------------
# Helper Functions - Formatting & Aggregation
# ---------------------------------------------------------------------------
def _format_access_log_response(log: AccessLog) -> AccessLogOut:
    """Format an AccessLog database model into an AccessLogOut schema.

    Args:
        log (AccessLog): Access log database entity.

    Returns:
        AccessLogOut: Serialized access log response model.
    """
    ts = log.timestamp or datetime.now(timezone.utc)
    return AccessLogOut(
        id=log.id,
        log_number=log.log_number or 0,
        timestamp=ts,
        time=ts.strftime("%H:%M:%S"),
        date=ts.strftime("%d/%m/%Y"),
        full_timestamp=ts.strftime("%H:%M:%S - %d/%m/%Y"),
        user_id=log.user_id,
        employee_id=log.employee_id,
        user_name=log.user_name or "Người lạ (Unknown)",
        department=log.department or "Khách",
        door_id=log.door_id,
        door_name=log.door_name or "Cửa chính",
        camera_id=log.camera_id,
        camera_name=log.camera_name or "Camera",
        result=log.result,
        confidence=log.confidence,
        cosine_score=log.cosine_score,
        face_distance=log.face_distance,
        liveness_passed=log.liveness_passed,
        liveness_score=log.liveness_score,
        latency_ms=log.latency_ms,
        ai_model=log.ai_model,
        relay_status=log.relay_status,
        is_unknown=log.is_unknown,
        is_masked=log.is_masked,
    )


def _resolve_analytics_date_range(
    range_type: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
    now_vn: datetime,
) -> Tuple[date, date]:
    """Parse and resolve start and end dates for analytics queries.

    Args:
        range_type (Optional[str]): Preset string like '7days' or '30days'.
        start_date (Optional[str]): ISO date string (YYYY-MM-DD).
        end_date (Optional[str]): ISO date string (YYYY-MM-DD).
        now_vn (datetime): Current localized datetime in Vietnam timezone.

    Returns:
        Tuple[date, date]: Resolved (start_date, end_date) pair in chronological order.
    """
    # Case 1: Custom date strings provided
    if start_date or end_date:
        try:
            s_date = datetime.strptime(start_date, "%Y-%m-%d").date() if start_date else now_vn.date()
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Định dạng start_date '{start_date}' không hợp lệ (YYYY-MM-DD).",
            ) from exc

        try:
            e_date = datetime.strptime(end_date, "%Y-%m-%d").date() if end_date else s_date
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Định dạng end_date '{end_date}' không hợp lệ (YYYY-MM-DD).",
            ) from exc
    else:
        # Case 2: Preset ranges
        if range_type == "7days":
            s_date = (now_vn - timedelta(days=6)).date()
            e_date = now_vn.date()
        elif range_type == "30days":
            s_date = (now_vn - timedelta(days=29)).date()
            e_date = now_vn.date()
        else:
            s_date = now_vn.date()
            e_date = now_vn.date()

    # Ensure chronological order
    if s_date > e_date:
        s_date, e_date = e_date, s_date

    return s_date, e_date


def _get_hourly_bucket_index(hour: int) -> int:
    """Map a 24-hour hour value to one of 9 hourly bins.

    Args:
        hour (int): Hour value between 0 and 23.

    Returns:
        int: Index between 0 and 8.
    """
    if 0 <= hour < 3:
        return 0
    if 3 <= hour < 6:
        return 1
    if 6 <= hour < 8:
        return 2
    if 8 <= hour < 10:
        return 3
    if 10 <= hour < 13:
        return 4
    if 13 <= hour < 16:
        return 5
    if 16 <= hour < 19:
        return 6
    if 19 <= hour < 22:
        return 7
    return 8


def _aggregate_hourly_buckets(
    logs: List[AccessLog],
) -> Tuple[List[str], List[int], List[int]]:
    """Aggregate log events into 9 hourly bins across a single 24-hour day.

    Args:
        logs (List[AccessLog]): List of access logs in the target timeframe.

    Returns:
        Tuple[List[str], List[int], List[int]]: Labels, granted counts, and denied counts.
    """
    series_granted = [0] * len(HOURLY_LABELS)
    series_denied = [0] * len(HOURLY_LABELS)

    for entry in logs:
        if not entry.timestamp:
            continue
        hour = entry.timestamp.astimezone(VIETNAM_TIMEZONE).hour
        bucket_index = _get_hourly_bucket_index(hour)
        if entry.result == "GRANTED":
            series_granted[bucket_index] += 1
        else:
            series_denied[bucket_index] += 1

    return HOURLY_LABELS, series_granted, series_denied


def _aggregate_daily_buckets(
    logs: List[AccessLog],
    start_date: date,
    days_count: int,
) -> Tuple[List[str], List[int], List[int]]:
    """Aggregate log events into individual daily buckets for ranges up to 14 days.

    Args:
        logs (List[AccessLog]): List of access logs.
        start_date (date): Beginning date of the range.
        days_count (int): Number of days in the span.

    Returns:
        Tuple[List[str], List[int], List[int]]: Labels, granted counts, and denied counts.
    """
    dates_list = [start_date + timedelta(days=offset) for offset in range(days_count + 1)]
    labels = [d.strftime("%d/%m") for d in dates_list]
    granted_map = {d: 0 for d in dates_list}
    denied_map = {d: 0 for d in dates_list}

    for entry in logs:
        if not entry.timestamp:
            continue
        log_date = entry.timestamp.astimezone(VIETNAM_TIMEZONE).date()
        if log_date in granted_map:
            if entry.result == "GRANTED":
                granted_map[log_date] += 1
            else:
                denied_map[log_date] += 1

    series_granted = [granted_map[d] for d in dates_list]
    series_denied = [denied_map[d] for d in dates_list]
    return labels, series_granted, series_denied


def _aggregate_interval_buckets(
    logs: List[AccessLog],
    start_date: date,
    end_date: date,
    days_count: int,
) -> Tuple[List[str], List[int], List[int], List[Tuple[date, date]]]:
    """Aggregate log events into 10 uniform buckets for spans longer than 14 days.

    Args:
        logs (List[AccessLog]): Access logs within the timeframe.
        start_date (date): Range start date.
        end_date (date): Range end date.
        days_count (int): Total days difference.

    Returns:
        Tuple: (Labels, granted series, denied series, interval tuples).
    """
    num_buckets = 10
    total_days = days_count + 1
    bucket_size = total_days / num_buckets

    intervals: List[Tuple[date, date]] = []
    labels: List[str] = []

    for bucket_idx in range(num_buckets):
        b_start = start_date + timedelta(days=int(round(bucket_idx * bucket_size)))
        b_end = start_date + timedelta(days=int(round((bucket_idx + 1) * bucket_size)) - 1)
        if b_end > end_date or bucket_idx == num_buckets - 1:
            b_end = end_date
        intervals.append((b_start, b_end))
        labels.append(b_end.strftime("%d/%m"))

    series_granted = [0] * len(intervals)
    series_denied = [0] * len(intervals)

    for entry in logs:
        if not entry.timestamp:
            continue
        log_date = entry.timestamp.astimezone(VIETNAM_TIMEZONE).date()
        for idx, (b_start, b_end) in enumerate(intervals):
            if b_start <= log_date <= b_end:
                if entry.result == "GRANTED":
                    series_granted[idx] += 1
                else:
                    series_denied[idx] += 1
                break

    return labels, series_granted, series_denied, intervals


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
@router.get("/stats", response_model=DashboardStatsOut)
def get_dashboard_stats(
    current_user: User = Depends(require_permission("dashboard:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Calculate aggregated KPI metrics across users, access logs, cameras, and alerts.

    Args:
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        DashboardStatsOut: Comprehensive system dashboard metrics.
    """
    now_vn = datetime.now(VIETNAM_TIMEZONE)
    today_start = now_vn.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)

    # Step 1: Active user metrics
    total_users = db.query(User).filter(User.is_deleted == False).count()

    # Step 2: Access log counts
    today_entries = db.query(AccessLog).filter(AccessLog.timestamp >= today_start).count()
    success_recognitions = db.query(AccessLog).filter(AccessLog.result == "GRANTED").count()
    denied_access = db.query(AccessLog).filter(AccessLog.result != "GRANTED").count()

    # Step 3: Camera operational status
    total_cameras = db.query(Camera).filter(Camera.is_deleted == False).count()
    active_cameras = db.query(Camera).filter(
        Camera.is_deleted == False,
        Camera.status == "Online",
    ).count()

    # Step 4: Security alerts count
    total_alerts = db.query(Alert).count()
    unresolved_alerts = db.query(Alert).filter(Alert.status == "UNRESOLVED").count()

    # Step 5: Rate calculation
    total_logs = success_recognitions + denied_access
    success_rate = round((success_recognitions / total_logs) * 100, 1) if total_logs > 0 else 0.0

    return DashboardStatsOut(
        total_users=total_users,
        today_entries=today_entries,
        success_recognitions=success_recognitions,
        denied_access=denied_access,
        active_cameras=active_cameras,
        total_cameras=total_cameras,
        unresolved_alerts=unresolved_alerts,
        total_alerts=total_alerts,
        recognition_rate=success_rate,
        today_access_count=today_entries,
        granted_count=success_recognitions,
        denied_count=denied_access,
        success_rate=success_rate,
    )


@router.get("/recent-logs", response_model=List[AccessLogOut])
def get_dashboard_recent_logs(
    limit: int = DEFAULT_RECENT_LOGS_LIMIT,
    current_user: User = Depends(require_permission("dashboard:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve the most recent access log entries for dashboard activity feeds.

    Args:
        limit (int): Maximum number of log records to return.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        List[AccessLogOut]: Ordered list of recent access attempts.
    """
    recent_logs = (
        db.query(AccessLog)
        .order_by(AccessLog.timestamp.desc())
        .limit(limit)
        .all()
    )
    return [_format_access_log_response(log) for log in recent_logs]


@router.get("/ai-engine", response_model=AiEngineStatusOut)
def get_ai_engine_status(
    current_user: User = Depends(require_permission("dashboard:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve operational telemetry and performance indicators for the AI inference engine.

    Args:
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        AiEngineStatusOut: AI model metadata, latency, FPS, and confidence stats.
    """
    # Step 1: Query recent average latency and confidence
    recent_stats = (
        db.query(
            func.avg(AccessLog.latency_ms).label("avg_lat"),
            func.avg(AccessLog.confidence).label("avg_conf"),
        )
        .filter(AccessLog.result == "GRANTED")
        .first()
    )

    avg_latency = round(float(recent_stats.avg_lat)) if recent_stats and recent_stats.avg_lat else None
    avg_confidence = round(float(recent_stats.avg_conf), 1) if recent_stats and recent_stats.avg_conf else None

    # Step 2: Determine live connection state based on camera availability
    active_camera_count = db.query(Camera).filter(
        Camera.is_deleted == False,
        Camera.status == "Online",
    ).count()
    is_live = active_camera_count > 0

    return AiEngineStatusOut(
        model_name=DEFAULT_AI_MODEL_NAME,
        detector_name=DEFAULT_AI_DETECTOR_NAME,
        status="ONLINE" if is_live else "STANDBY",
        latency_ms=avg_latency,
        processing_fps=30 if is_live else None,
        avg_confidence=avg_confidence,
        inference_load=35 if is_live else 0,
        frame_buffer_load=20 if is_live else 0,
        is_live_service_connected=is_live,
    )


@router.get("/analytics", response_model=DashboardAnalyticsOut)
def get_dashboard_analytics(
    range_type: Optional[str] = Query(None, alias="range"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    current_user: User = Depends(require_permission("dashboard:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Compute aggregated access traffic analytics across custom or preset calendar spans.

    Args:
        range_type (Optional[str]): Preset shortcut ('7days', '30days').
        start_date (Optional[str]): Start date in YYYY-MM-DD format.
        end_date (Optional[str]): End date in YYYY-MM-DD format.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        DashboardAnalyticsOut: Time-series analytics with peak traffic analysis.
    """
    now_vn = datetime.now(timezone.utc).astimezone(VIETNAM_TIMEZONE)
    resolved_start, resolved_end = _resolve_analytics_date_range(range_type, start_date, end_date, now_vn)
    days_difference = (resolved_end - resolved_start).days

    # Step 1: Establish localized query bounds
    start_boundary = datetime(
        resolved_start.year, resolved_start.month, resolved_start.day,
        0, 0, 0, tzinfo=VIETNAM_TIMEZONE,
    )
    end_boundary = datetime(
        resolved_end.year, resolved_end.month, resolved_end.day,
        23, 59, 59, 999999, tzinfo=VIETNAM_TIMEZONE,
    )

    # Step 2: Fetch raw logs within time bounds
    logs = db.query(AccessLog).filter(
        AccessLog.timestamp >= start_boundary,
        AccessLog.timestamp <= end_boundary,
    ).all()

    # Step 3: Bucket aggregation according to duration
    intervals: List[Tuple[date, date]] = []
    if days_difference == 0:
        labels, series_granted, series_denied = _aggregate_hourly_buckets(logs)
    elif days_difference <= 14:
        labels, series_granted, series_denied = _aggregate_daily_buckets(logs, resolved_start, days_difference)
    else:
        labels, series_granted, series_denied, intervals = _aggregate_interval_buckets(
            logs, resolved_start, resolved_end, days_difference,
        )

    # Step 4: Compute totals and rate
    total_granted = sum(series_granted)
    total_denied = sum(series_denied)
    total_access = total_granted + total_denied
    overall_rate = round((total_granted / total_access * 100), 1) if total_access > 0 else 0.0

    # Step 5: Identify peak interval
    max_slot_volume = 0
    peak_slot_index = 0
    for idx, label_text in enumerate(labels):
        slot_volume = series_granted[idx] + series_denied[idx]
        if slot_volume > max_slot_volume:
            max_slot_volume = slot_volume
            peak_slot_index = idx

    peak_label = labels[peak_slot_index] if labels else "08:00 - 10:00"
    if days_difference == 0:
        next_label = labels[peak_slot_index + 1] if peak_slot_index + 1 < len(labels) else "24:00"
        peak_label = f"{peak_label} - {next_label}"
    elif days_difference <= 14:
        peak_label = (resolved_start + timedelta(days=peak_slot_index)).strftime("%d/%m/%Y")
    else:
        if intervals and peak_slot_index < len(intervals):
            peak_label = f"{intervals[peak_slot_index][0].strftime('%d/%m')} - {intervals[peak_slot_index][1].strftime('%d/%m')}"

    peak_granted_count = series_granted[peak_slot_index] if peak_slot_index < len(series_granted) else 0
    peak_rate = round((peak_granted_count / max_slot_volume * 100), 1) if max_slot_volume > 0 else 0.0
    range_summary = f"{resolved_start.strftime('%d/%m/%Y')} - {resolved_end.strftime('%d/%m/%Y')}"

    return DashboardAnalyticsOut(
        range=range_summary,
        total_access=total_access,
        granted_count=total_granted,
        denied_count=total_denied,
        success_rate=overall_rate,
        peak_label=peak_label,
        peak_count=max_slot_volume,
        peak_rate=peak_rate,
        labels=labels,
        series_granted=series_granted,
        series_denied=series_denied,
    )
