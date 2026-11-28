"""
Reports and analytics API endpoints for FaceGate AI.

Provides database aggregations for traffic distributions, top visitor activity,
first-in/last-out time attendance tracking, and Excel-compatible CSV exports.
"""
import csv
from datetime import date as dt_date, datetime, timedelta, timezone
import io
from typing import Any, Dict, List, Optional, Tuple
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.security import require_permission
from app.database.session import get_db
from app.models.access_log import AccessLog
from app.models.user import User
from app.schemas.common import (
    AttendanceRecord,
    AttendanceReportOut,
    AttendanceSummary,
    DistributionData,
    ReportSummaryOut,
    TopUserItem,
    TrafficDataPoint,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
WORK_DAY_START_MINUTES = 510       # 08:30 in minutes
WORK_DAY_END_MINUTES = 1050        # 17:30 in minutes
OVERTIME_MINIMUM_HOURS = 8.5
MINIMUM_STANDARD_WORK_HOURS = 7.5
VIETNAM_UTC_OFFSET_HOURS = 7
VIETNAM_TIMEZONE = timezone(timedelta(hours=VIETNAM_UTC_OFFSET_HOURS))

TOP_USERS_LIMIT = 5
SECONDS_PER_HOUR = 3600.0

router = APIRouter()


# ---------------------------------------------------------------------------
# Attendance Calculation Helpers
# ---------------------------------------------------------------------------
def _evaluate_attendance_status(
    log_count: int,
    first_time_vn: datetime,
    last_time_vn: datetime,
    worked_hours: float,
) -> Tuple[str, str, int, int]:
    """Evaluate attendance status, late minutes, and early departure minutes.

    Args:
        log_count (int): Number of access logs recorded for the user today.
        first_time_vn (datetime): Earliest scan timestamp in Vietnam timezone.
        last_time_vn (datetime): Latest scan timestamp in Vietnam timezone.
        worked_hours (float): Computed work hours between first and last punch.

    Returns:
        Tuple[str, str, int, int]: (status_key, status_label, late_minutes, early_minutes).
    """
    check_in_minutes = first_time_vn.hour * 60 + first_time_vn.minute
    check_out_minutes = last_time_vn.hour * 60 + last_time_vn.minute

    late_minutes = max(0, check_in_minutes - WORK_DAY_START_MINUTES)
    early_minutes = (
        max(0, WORK_DAY_END_MINUTES - check_out_minutes)
        if log_count > 1 and check_out_minutes < WORK_DAY_END_MINUTES
        else 0
    )

    if late_minutes > 0:
        return "LATE", f"Đi muộn ({late_minutes}p)", late_minutes, early_minutes

    if log_count == 1:
        return "SINGLE_PUNCH", "Đang làm việc", late_minutes, early_minutes

    if early_minutes > 0 and worked_hours < MINIMUM_STANDARD_WORK_HOURS:
        return "EARLY_LEAVE", f"Về sớm ({early_minutes}p)", late_minutes, early_minutes

    if worked_hours >= OVERTIME_MINIMUM_HOURS:
        return "OVERTIME", "Làm thêm giờ (OT)", late_minutes, early_minutes

    return "ON_TIME", "Đúng giờ", late_minutes, early_minutes


def _compute_daily_attendance(
    db: Session,
    target_date: dt_date,
    department: Optional[str] = None,
    status_filter: Optional[str] = None,
) -> Tuple[AttendanceSummary, List[AttendanceRecord]]:
    """Compute First-IN / Last-OUT daily time attendance metrics for all active staff.

    Args:
        db (Session): Database session.
        target_date (dt_date): Calendar date for the report.
        department (Optional[str]): Department filter pattern.
        status_filter (Optional[str]): Status filter (e.g., 'ON_TIME', 'LATE', 'ABSENT').

    Returns:
        Tuple[AttendanceSummary, List[AttendanceRecord]]: Aggregated summary and itemized records.
    """
    # Step 1: Establish Vietnam local day bounds (00:00:00 -> 23:59:59 UTC+7) converted to UTC
    day_start = datetime(
        target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=VIETNAM_TIMEZONE
    ).astimezone(timezone.utc)
    day_end = day_start + timedelta(days=1)

    # Step 2: Query active users
    user_query = db.query(User).filter(User.status == "ACTIVE")
    if department:
        user_query = user_query.filter(User.department.ilike(f"%{department.strip()}%"))
    users = user_query.order_by(User.employee_id.asc()).all()

    # Step 3: Query granted access logs for the day
    logs = (
        db.query(AccessLog)
        .filter(
            AccessLog.timestamp >= day_start,
            AccessLog.timestamp < day_end,
            AccessLog.result == "GRANTED",
            AccessLog.employee_id.isnot(None),
        )
        .order_by(AccessLog.timestamp.asc())
        .all()
    )

    # Step 4: Group logs by employee ID
    logs_by_employee: Dict[str, List[AccessLog]] = {}
    for entry in logs:
        employee_key = entry.employee_id
        if employee_key not in logs_by_employee:
            logs_by_employee[employee_key] = []
        logs_by_employee[employee_key].append(entry)

    records: List[AttendanceRecord] = []
    total_worked_hours = 0.0
    present_count = 0
    on_time_count = 0
    late_count = 0
    formatted_date_str = target_date.strftime("%Y-%m-%d")

    # Step 5: Evaluate attendance for each employee
    for current_staff in users:
        emp_logs = logs_by_employee.get(current_staff.employee_id, [])

        if not emp_logs:
            if status_filter and status_filter.upper() not in ("ALL", "ABSENT"):
                continue
            records.append(
                AttendanceRecord(
                    employee_id=current_staff.employee_id,
                    name=current_staff.full_name,
                    department=current_staff.department or "Chưa phân ban",
                    date=formatted_date_str,
                    check_in=None,
                    check_out=None,
                    first_door=None,
                    last_door=None,
                    working_hours=0.0,
                    status="ABSENT",
                    status_label="Vắng mặt",
                    late_minutes=0,
                    early_minutes=0,
                )
            )
            continue

        present_count += 1
        first_log = emp_logs[0]
        last_log = emp_logs[-1]

        # Convert timestamps to Vietnam local time (UTC+7).
        # Use proper astimezone() to handle both naive and tz-aware datetime objects,
        # avoiding DST or offset errors from naive timedelta addition.
        def _to_vietnam_time(ts: Optional[datetime]) -> datetime:
            """Convert a UTC timestamp (naive or aware) to Vietnam local time (UTC+7)."""
            if ts is None:
                return datetime.now(VIETNAM_TIMEZONE)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            return ts.astimezone(VIETNAM_TIMEZONE)

        first_vn = _to_vietnam_time(first_log.timestamp)
        last_vn = _to_vietnam_time(last_log.timestamp)

        check_in_str = first_vn.strftime("%H:%M:%S")
        # Check-out chỉ hiển thị khi có ít nhất 2 lượt quét khác nhau.
        # Nếu chỉ có 1 lần quét → nhân viên chưa ra → hiển thị None ("Chưa ra")
        check_out_str = last_vn.strftime("%H:%M:%S") if len(emp_logs) > 1 else None

        # Calculate working duration
        if len(emp_logs) > 1 and last_log.timestamp and first_log.timestamp:
            elapsed_seconds = max(0, (last_log.timestamp - first_log.timestamp).total_seconds())
            hours_worked = round(elapsed_seconds / SECONDS_PER_HOUR, 2)
        else:
            # Single punch: nhân viên chưa ra hoặc chỉ có 1 lượt ghi nhận
            hours_worked = 0.0

        total_worked_hours += hours_worked

        # Evaluate attendance compliance
        att_status, status_label, late_min, early_min = _evaluate_attendance_status(
            len(emp_logs), first_vn, last_vn, hours_worked,
        )

        if att_status == "LATE":
            late_count += 1
        else:
            on_time_count += 1

        if status_filter and status_filter.upper() != "ALL" and att_status != status_filter.upper():
            continue

        records.append(
            AttendanceRecord(
                employee_id=current_staff.employee_id,
                name=current_staff.full_name,
                department=current_staff.department or "Chưa phân ban",
                date=formatted_date_str,
                check_in=check_in_str,
                check_out=check_out_str,
                first_door=first_log.door_name,
                last_door=last_log.door_name,
                working_hours=hours_worked,
                status=att_status,
                status_label=status_label,
                late_minutes=late_min,
                early_minutes=early_min,
            )
        )

    # Step 6: Summary aggregation
    avg_hours = round(total_worked_hours / max(1, present_count), 1) if present_count > 0 else 0.0
    summary = AttendanceSummary(
        total_employees=len(users),
        present_count=present_count,
        on_time_count=on_time_count,
        late_count=late_count,
        avg_working_hours=avg_hours,
    )

    return summary, records


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
@router.get("/summary", response_model=ReportSummaryOut)
def get_report_summary(
    range_type: str = Query("today", description="today, 7days, or 30days"),
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Compute aggregated operational report metrics for the requested timeframe.

    Args:
        range_type (str): Requested timeframe ('today', '7days', or '30days').
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        ReportSummaryOut: High-level KPI summary, distribution, and traffic curves.
    """
    now = datetime.now(timezone.utc)
    if range_type == "30days":
        start_time = now - timedelta(days=30)
    elif range_type == "7days":
        start_time = now - timedelta(days=7)
    else:
        start_time = now.replace(hour=0, minute=0, second=0, microsecond=0)

    # Step 1: Base query
    base_query = db.query(AccessLog).filter(AccessLog.timestamp >= start_time)
    total_access = base_query.count()

    # Step 2: Distribution metrics
    granted_count = base_query.filter(AccessLog.result == "GRANTED").count()
    denied_count = base_query.filter(AccessLog.result == "DENIED").count()
    unknown_count = base_query.filter(AccessLog.result.in_(["UNKNOWN", "LOW CONF"])).count()

    granted_pct = round((granted_count / total_access) * 100, 1) if total_access > 0 else 0.0
    denied_pct = round((denied_count / total_access) * 100, 1) if total_access > 0 else 0.0
    unknown_pct = round((unknown_count / total_access) * 100, 1) if total_access > 0 else 0.0

    distribution = DistributionData(
        granted_count=granted_count,
        denied_count=denied_count,
        unknown_count=unknown_count,
        granted_pct=granted_pct,
        denied_pct=denied_pct,
        unknown_pct=unknown_pct,
    )

    # Step 3: Traffic series interpolation
    traffic_points: List[TrafficDataPoint] = []
    if range_type == "today":
        for hour_slot in range(6, 24, 2):
            slot_start = start_time.replace(hour=hour_slot, minute=0, second=0)
            slot_end = slot_start + timedelta(hours=2)
            slot_count = (
                db.query(AccessLog)
                .filter(AccessLog.timestamp >= slot_start, AccessLog.timestamp < slot_end)
                .count()
            )
            traffic_points.append(TrafficDataPoint(label=f"{hour_slot:02d}:00", value=slot_count))
    elif range_type == "7days":
        for day_offset in range(6, -1, -1):
            target_calendar_day = (now - timedelta(days=day_offset)).date()
            slot_count = (
                db.query(AccessLog)
                .filter(func.date(AccessLog.timestamp) == target_calendar_day)
                .count()
            )
            day_label = (now - timedelta(days=day_offset)).strftime("%a")
            traffic_points.append(TrafficDataPoint(label=day_label, value=slot_count))
    else:
        for day_offset in range(25, -1, -5):
            interval_start = now - timedelta(days=day_offset + 5)
            interval_end = now - timedelta(days=day_offset)
            slot_count = (
                db.query(AccessLog)
                .filter(AccessLog.timestamp >= interval_start, AccessLog.timestamp < interval_end)
                .count()
            )
            interval_label = interval_end.strftime("%d/%m")
            traffic_points.append(TrafficDataPoint(label=interval_label, value=slot_count))

    # Step 4: Top frequent users
    top_user_rows = (
        db.query(
            AccessLog.employee_id,
            AccessLog.user_name,
            AccessLog.department,
            func.count(AccessLog.id).label("cnt"),
            func.max(AccessLog.timestamp).label("last_acc"),
        )
        .filter(AccessLog.employee_id.isnot(None))
        .group_by(AccessLog.employee_id, AccessLog.user_name, AccessLog.department)
        .order_by(func.count(AccessLog.id).desc())
        .limit(TOP_USERS_LIMIT)
        .all()
    )

    top_users = [
        TopUserItem(
            employee_id=row.employee_id or "",
            full_name=row.user_name or "",
            department=row.department or "",
            access_count=row.cnt,
            last_access=row.last_acc,
        )
        for row in top_user_rows
    ]

    # Step 5: Breakdown by Door and Camera
    door_rows = (
        db.query(AccessLog.door_name, func.count(AccessLog.id).label("cnt"))
        .filter(AccessLog.door_name.isnot(None))
        .group_by(AccessLog.door_name)
        .order_by(func.count(AccessLog.id).desc())
        .all()
    )
    by_door = [{"name": row.door_name, "count": row.cnt} for row in door_rows]

    cam_rows = (
        db.query(AccessLog.camera_name, func.count(AccessLog.id).label("cnt"))
        .filter(AccessLog.camera_name.isnot(None))
        .group_by(AccessLog.camera_name)
        .order_by(func.count(AccessLog.id).desc())
        .all()
    )
    by_camera = [{"name": row.camera_name, "count": row.cnt} for row in cam_rows]

    return ReportSummaryOut(
        range=range_type,
        total_access=total_access,
        traffic=traffic_points,
        distribution=distribution,
        top_users=top_users,
        by_door=by_door,
        by_camera=by_camera,
    )


@router.get("/export")
def export_report_csv(
    range_type: str = Query("today"),
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Response:
    """Export aggregated operational summary report into a CSV attachment.

    Args:
        range_type (str): Requested time range.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        Response: CSV file response.
    """
    summary = get_report_summary(range_type, current_user, db)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["BÁO CÁO HOẠT ĐỘNG FACEGATE AI", f"Khoảng thời gian: {range_type}"])
    writer.writerow([])

    writer.writerow(["TỔNG HỢP"])
    writer.writerow(["Tổng lượt truy cập", summary.total_access])
    writer.writerow(["Cho phép (GRANTED)", summary.distribution.granted_count, f"{summary.distribution.granted_pct}%"])
    writer.writerow(["Từ chối (DENIED)", summary.distribution.denied_count, f"{summary.distribution.denied_pct}%"])
    writer.writerow(["Người lạ (UNKNOWN)", summary.distribution.unknown_count, f"{summary.distribution.unknown_pct}%"])
    writer.writerow([])

    writer.writerow(["TOP NGƯỜI DÙNG RA VÀO"])
    writer.writerow(["Mã Nhân Viên", "Họ Tên", "Phòng Ban", "Số Lần"])
    for u in summary.top_users:
        writer.writerow([u.employee_id, u.full_name, u.department, u.access_count])
    writer.writerow([])

    writer.writerow(["TRUY CẬP THEO CỬA"])
    writer.writerow(["Tên Cửa", "Số Lượt"])
    for d in summary.by_door:
        writer.writerow([d["name"], d["count"]])

    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=report_{range_type}.csv"},
    )


@router.get("/attendance", response_model=AttendanceReportOut)
def get_daily_attendance(
    date: Optional[str] = Query(None, description="Target date YYYY-MM-DD (defaults to today)"),
    department: Optional[str] = Query(None, description="Filter by department"),
    status: Optional[str] = Query("ALL", description="Filter by status: ALL, ON_TIME, LATE, ABSENT, etc."),
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve daily First-IN / Last-OUT time attendance records from FaceGate logs.

    Args:
        date (Optional[str]): Date string in YYYY-MM-DD format.
        department (Optional[str]): Department filter string.
        status (Optional[str]): Attendance status filter.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        AttendanceReportOut: Attendance records and daily metrics.
    """
    if date:
        try:
            target_date = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            target_date = datetime.now(VIETNAM_TIMEZONE).date()
    else:
        target_date = datetime.now(VIETNAM_TIMEZONE).date()

    summary, records = _compute_daily_attendance(db, target_date, department, status)

    return AttendanceReportOut(
        date=target_date.strftime("%Y-%m-%d"),
        summary=summary,
        records=records,
    )


@router.get("/attendance/export")
def export_attendance_csv(
    date: Optional[str] = Query(None, description="Target date YYYY-MM-DD"),
    department: Optional[str] = Query(None),
    status: Optional[str] = Query("ALL"),
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Response:
    """Export First-IN / Last-OUT Attendance Report to CSV with UTF-8 BOM for Microsoft Excel.

    Args:
        date (Optional[str]): Target date YYYY-MM-DD.
        department (Optional[str]): Department filter string.
        status (Optional[str]): Status filter string.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        Response: Encoded CSV file stream with UTF-8 BOM.
    """
    if date:
        try:
            target_date = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            target_date = datetime.now(VIETNAM_TIMEZONE).date()
    else:
        target_date = datetime.now(VIETNAM_TIMEZONE).date()

    date_str = target_date.strftime("%Y-%m-%d")
    summary, records = _compute_daily_attendance(db, target_date, department, status)

    output = io.StringIO()
    writer = csv.writer(output)

    # Header metadata
    writer.writerow(["BẢNG CHẤM CÔNG NHẬN DIỆN KHUÔN MẶT - FACEGATE AI", f"Ngày: {date_str}"])
    writer.writerow([
        f"Tổng nhân viên: {summary.total_employees}",
        f"Có mặt: {summary.present_count}",
        f"Đúng giờ: {summary.on_time_count}",
        f"Đi muộn: {summary.late_count}",
        f"Giờ làm TB: {summary.avg_working_hours}h",
    ])
    writer.writerow([])

    # Column titles
    writer.writerow([
        "Mã Nhân Viên", "Họ và Tên", "Phòng Ban", "Ngày",
        "Giờ Vào (Check-In)", "Giờ Ra (Check-Out)",
        "Cửa Check-In", "Cửa Check-Out", "Tổng Giờ Làm (h)",
        "Trạng Thái", "Đi Muộn (phút)", "Về Sớm (phút)",
    ])

    for r in records:
        writer.writerow([
            r.employee_id,
            r.name,
            r.department,
            r.date,
            r.check_in or "--:--",
            r.check_out or "--:--",
            r.first_door or "--",
            r.last_door or "--",
            f"{r.working_hours:.2f}",
            r.status_label,
            r.late_minutes,
            r.early_minutes,
        ])

    bom_csv = "\ufeff" + output.getvalue()
    return Response(
        content=bom_csv,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=cham_cong_{date_str}.csv"},
    )
