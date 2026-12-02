"""
Enterprise HR Time & Attendance Service for FaceGate AI.
Provides shift policy management, lunch-break net hours, workday credits (1.0 / 0.5 / 0.0),
HR exception adjustments (leave, business trip, missed punch, excused late),
daily roll-call, multi-day payroll summary, monthly D1..D31 matrix, and punch timeline audit.
"""
from __future__ import annotations

from calendar import monthrange
from datetime import date as dt_date, datetime, time as dt_time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.models.access_log import AccessLog
from app.models.attendance_adjustment import AttendanceAdjustment
from app.models.setting import SystemSetting
from app.models.user import User

VIETNAM_UTC_OFFSET_HOURS = 7
VIETNAM_TIMEZONE = timezone(timedelta(hours=VIETNAM_UTC_OFFSET_HOURS))
SECONDS_PER_HOUR = 3600.0
HR_POLICY_SETTING_KEY = "hr_shift_policy"

WEEKDAY_LABELS_VN = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]

DEFAULT_HR_SHIFT_POLICY: Dict[str, Any] = {
    "shift_name": "Ca Hành chính chuẩn",
    "work_start": "08:30",
    "work_end": "17:30",
    "grace_minutes": 0,
    "lunch_start": "12:00",
    "lunch_end": "13:00",
    "lunch_deduct_minutes": 60,
    "full_day_min_hours": 7.0,
    "half_day_min_hours": 3.5,
    "overtime_threshold_hours": 8.0,
    "work_days": [1, 2, 3, 4, 5],  # 1=Mon .. 7=Sun
}

ADJUSTMENT_LABELS: Dict[str, str] = {
    "FORGOT_PUNCH": "Bổ sung giờ chấm công",
    "EXCUSED_LATE": "Miễn phạt đi muộn (Có phép)",
    "LEAVE_PAID": "Nghỉ phép có lương",
    "HALF_DAY_LEAVE": "Nghỉ phép nửa ngày",
    "BUSINESS_TRIP": "Đi công tác ngoài",
    "WFH": "Làm việc từ xa (WFH)",
    "UNPAID_LEAVE": "Nghỉ không lương",
}

_ENSURED_ENGINES: set[int] = set()


def ensure_attendance_schema(bind: Any) -> None:
    """Create attendance_adjustments table idempotently if missing."""
    if bind is None:
        return
    eng_id = id(bind)
    if eng_id in _ENSURED_ENGINES:
        return
    try:
        AttendanceAdjustment.__table__.create(bind=bind, checkfirst=True)
        _ENSURED_ENGINES.add(eng_id)
    except Exception:
        pass


def to_vn_time(ts: Optional[datetime]) -> datetime:
    """Convert naive or aware datetime to Vietnam local timezone (UTC+7)."""
    if ts is None:
        return datetime.now(VIETNAM_TIMEZONE)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(VIETNAM_TIMEZONE)


def _parse_hhmm(value: str, fallback: Tuple[int, int]) -> int:
    """Convert HH:MM or HH:MM:SS string into minutes from 00:00."""
    try:
        parts = str(value).strip().split(":")
        h = max(0, min(23, int(parts[0])))
        m = max(0, min(59, int(parts[1]))) if len(parts) > 1 else 0
        return h * 60 + m
    except Exception:
        return fallback[0] * 60 + fallback[1]


def _normalize_policy(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    merged = dict(DEFAULT_HR_SHIFT_POLICY)
    if isinstance(raw, dict):
        for k in DEFAULT_HR_SHIFT_POLICY:
            if k in raw and raw[k] is not None:
                merged[k] = raw[k]
    merged["grace_minutes"] = max(0, min(120, int(merged["grace_minutes"])))
    merged["lunch_deduct_minutes"] = max(0, min(180, int(merged["lunch_deduct_minutes"])))
    merged["full_day_min_hours"] = max(4.0, min(12.0, float(merged["full_day_min_hours"])))
    merged["half_day_min_hours"] = max(1.0, min(6.0, float(merged["half_day_min_hours"])))
    merged["overtime_threshold_hours"] = max(6.0, min(14.0, float(merged["overtime_threshold_hours"])))
    wd = merged.get("work_days") or [1, 2, 3, 4, 5]
    merged["work_days"] = sorted({int(d) for d in wd if 1 <= int(d) <= 7}) or [1, 2, 3, 4, 5]
    return merged


def get_hr_shift_policy(db: Session) -> Dict[str, Any]:
    """Read active HR shift & attendance policy from SystemSetting."""
    setting = db.query(SystemSetting).filter(SystemSetting.key == HR_POLICY_SETTING_KEY).first()
    return _normalize_policy(setting.value if setting else None)


def save_hr_shift_policy(db: Session, updates: Dict[str, Any]) -> Dict[str, Any]:
    """Persist HR shift & attendance policy to SystemSetting."""
    current = get_hr_shift_policy(db)
    current.update({k: v for k, v in updates.items() if v is not None})
    normalized = _normalize_policy(current)
    setting = db.query(SystemSetting).filter(SystemSetting.key == HR_POLICY_SETTING_KEY).first()
    if setting:
        setting.value = normalized
    else:
        setting = SystemSetting(
            key=HR_POLICY_SETTING_KEY,
            value=normalized,
            description="Chính sách ca làm việc, nghỉ trưa & tính công chuẩn doanh nghiệp",
            category="hr",
        )
        db.add(setting)
    db.commit()
    db.refresh(setting)
    return _normalize_policy(setting.value)


def _calc_lunch_overlap_hours(start_vn: datetime, end_vn: datetime, policy: Dict[str, Any]) -> float:
    """Compute overlapping lunch break duration (hours) between actual check-in/out."""
    deduct_cap = int(policy.get("lunch_deduct_minutes", 60))
    if deduct_cap <= 0 or end_vn <= start_vn:
        return 0.0
    lunch_s_min = _parse_hhmm(policy.get("lunch_start", "12:00"), (12, 0))
    lunch_e_min = _parse_hhmm(policy.get("lunch_end", "13:00"), (13, 0))
    if lunch_e_min <= lunch_s_min:
        return 0.0
    base = start_vn.replace(hour=0, minute=0, second=0, microsecond=0)
    l_start = base + timedelta(minutes=lunch_s_min)
    l_end = base + timedelta(minutes=lunch_e_min)
    overlap_start = max(start_vn, l_start)
    overlap_end = min(end_vn, l_end)
    if overlap_end <= overlap_start:
        return 0.0
    overlap_mins = min(deduct_cap, (overlap_end - overlap_start).total_seconds() / 60.0)
    return round(max(0.0, overlap_mins) / 60.0, 2)


def _parse_time_on_date(d: dt_date, hhmm: Optional[str]) -> Optional[datetime]:
    if not hhmm:
        return None
    try:
        parts = hhmm.strip().split(":")
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 0
        s = int(parts[2]) if len(parts) > 2 else 0
        return datetime(d.year, d.month, d.day, h, m, s, tzinfo=VIETNAM_TIMEZONE)
    except Exception:
        return None


def _evaluate_employee_day(
    day_logs: List[AccessLog],
    target_date: dt_date,
    policy: Dict[str, Any],
    adjustment: Optional[AttendanceAdjustment] = None,
) -> Dict[str, Any]:
    """
    Evaluate one employee's attendance on a single calendar day.
    Combines FaceGate camera logs + shift policy + HR adjustments.
    """
    start_min = _parse_hhmm(policy["work_start"], (8, 30))
    end_min = _parse_hhmm(policy["work_end"], (17, 30))
    grace_min = int(policy.get("grace_minutes", 0))
    full_min_h = float(policy.get("full_day_min_hours", 7.0))
    half_min_h = float(policy.get("half_day_min_hours", 3.5))
    ot_thresh_h = float(policy.get("overtime_threshold_hours", 8.0))
    work_days = set(policy.get("work_days", [1, 2, 3, 4, 5]))
    is_workday = target_date.isoweekday() in work_days

    confs = [float(l.confidence) for l in day_logs if l.confidence is not None and l.confidence > 0]
    avg_conf = round(sum(confs) / len(confs), 1) if confs else None

    first_log = day_logs[0] if day_logs else None
    last_log = day_logs[-1] if day_logs else None

    first_vn = to_vn_time(first_log.timestamp) if first_log else None
    last_vn = to_vn_time(last_log.timestamp) if len(day_logs) > 1 and last_log else None

    # Apply custom punch times from HR adjustment if present
    adj_type = adjustment.adjustment_type if adjustment else None
    adj_label = ADJUSTMENT_LABELS.get(adj_type, adj_type) if adj_type else None
    if adjustment:
        custom_in = _parse_time_on_date(target_date, adjustment.custom_check_in)
        custom_out = _parse_time_on_date(target_date, adjustment.custom_check_out)
        if custom_in and (first_vn is None or custom_in < first_vn):
            first_vn = custom_in
        if custom_out and (last_vn is None or custom_out > last_vn):
            last_vn = custom_out

    check_in_str = first_vn.strftime("%H:%M:%S") if first_vn else None
    check_out_str = last_vn.strftime("%H:%M:%S") if last_vn else None

    if first_vn and last_vn and last_vn > first_vn:
        gross_hours = round((last_vn - first_vn).total_seconds() / SECONDS_PER_HOUR, 2)
        lunch_deduct = _calc_lunch_overlap_hours(first_vn, last_vn, policy)
        net_hours = round(max(0.0, gross_hours - lunch_deduct), 2)
    else:
        gross_hours = 0.0
        net_hours = 0.0

    ot_hours = round(gross_hours - ot_thresh_h, 2) if gross_hours > ot_thresh_h else 0.0

    # Handle pure leave / business trip / WFH without physical gate logs
    if not day_logs and adjustment is None:
        if not is_workday:
            return {
                "check_in": None,
                "check_out": None,
                "first_door": None,
                "last_door": None,
                "gross_hours": 0.0,
                "net_hours": 0.0,
                "overtime_hours": 0.0,
                "work_credit": 0.0,
                "punch_count": 0,
                "avg_confidence": None,
                "status": "WEEKEND",
                "status_label": "Nghỉ cuối tuần",
                "matrix_code": "CN" if target_date.isoweekday() == 7 else "T7",
                "late_minutes": 0,
                "early_minutes": 0,
                "adjustment": adjustment,
                "adjustment_label": None,
            }
        return {
            "check_in": None,
            "check_out": None,
            "first_door": None,
            "last_door": None,
            "gross_hours": 0.0,
            "net_hours": 0.0,
            "overtime_hours": 0.0,
            "work_credit": 0.0,
            "punch_count": 0,
            "avg_confidence": None,
            "status": "ABSENT",
            "status_label": "Vắng mặt",
            "matrix_code": "V",
            "late_minutes": 0,
            "early_minutes": 0,
            "adjustment": None,
            "adjustment_label": None,
        }

    if not first_vn and adjustment is not None:
        if adj_type in ("LEAVE_PAID", "BUSINESS_TRIP", "WFH", "FORGOT_PUNCH", "EXCUSED_LATE"):
            credit = float(adjustment.work_credit_override) if adjustment.work_credit_override is not None else 1.0
            return {
                "check_in": check_in_str,
                "check_out": check_out_str,
                "first_door": "HR Giải trình",
                "last_door": "HR Giải trình",
                "gross_hours": round(credit * 8.0, 2),
                "net_hours": round(credit * 8.0, 2),
                "overtime_hours": 0.0,
                "work_credit": credit,
                "punch_count": len(day_logs),
                "avg_confidence": avg_conf,
                "status": "EXCUSED",
                "status_label": adj_label or "Đã duyệt công",
                "matrix_code": "P",
                "late_minutes": 0,
                "early_minutes": 0,
                "adjustment": adjustment,
                "adjustment_label": adj_label,
            }
        if adj_type == "HALF_DAY_LEAVE":
            credit = float(adjustment.work_credit_override) if adjustment.work_credit_override is not None else 0.5
            return {
                "check_in": None,
                "check_out": None,
                "first_door": "HR Nghỉ 1/2 ngày",
                "last_door": None,
                "gross_hours": 4.0,
                "net_hours": 4.0,
                "overtime_hours": 0.0,
                "work_credit": credit,
                "punch_count": 0,
                "avg_confidence": None,
                "status": "EXCUSED",
                "status_label": "Nghỉ phép 1/2 ngày",
                "matrix_code": "P/2",
                "late_minutes": 0,
                "early_minutes": 0,
                "adjustment": adjustment,
                "adjustment_label": adj_label,
            }
        if adj_type == "UNPAID_LEAVE":
            return {
                "check_in": None,
                "check_out": None,
                "first_door": None,
                "last_door": None,
                "gross_hours": 0.0,
                "net_hours": 0.0,
                "overtime_hours": 0.0,
                "work_credit": 0.0,
                "punch_count": 0,
                "avg_confidence": None,
                "status": "UNPAID_LEAVE",
                "status_label": "Nghỉ không lương",
                "matrix_code": "KL",
                "late_minutes": 0,
                "early_minutes": 0,
                "adjustment": adjustment,
                "adjustment_label": adj_label,
            }

    # Evaluate actual arrival/departure against shift rules
    in_min = first_vn.hour * 60 + first_vn.minute if first_vn else 0
    out_min = last_vn.hour * 60 + last_vn.minute if last_vn else 0

    raw_late = max(0, in_min - start_min)
    late_minutes = 0 if raw_late <= grace_min else raw_late
    if adj_type == "EXCUSED_LATE":
        late_minutes = 0

    early_minutes = max(0, end_min - out_min) if (last_vn is not None and out_min < end_min) else 0

    # Calculate workday credit (1.0 / 0.5 / 0.0)
    if adjustment and adjustment.work_credit_override is not None:
        work_credit = float(adjustment.work_credit_override)
    elif last_vn is None:
        # Single punch without checkout
        work_credit = 1.0 if adj_type in ("FORGOT_PUNCH", "EXCUSED_LATE", "BUSINESS_TRIP", "WFH") else 0.0
    elif net_hours >= full_min_h:
        work_credit = 1.0
    elif net_hours >= half_min_h:
        work_credit = 0.5
    else:
        work_credit = 0.0

    if adj_type == "HALF_DAY_LEAVE" and adjustment.work_credit_override is None:
        work_credit = min(1.0, work_credit + 0.5)

    if adj_type in ("FORGOT_PUNCH", "EXCUSED_LATE", "BUSINESS_TRIP", "WFH") and late_minutes == 0 and last_vn is not None:
        status = "ON_TIME"
        status_label = f"Đúng giờ ({adj_label})"
        matrix_code = "X"
    elif late_minutes > 0:
        status = "LATE"
        status_label = f"Đi muộn ({late_minutes}p)"
        matrix_code = "M"
    elif last_vn is None:
        status = "SINGLE_PUNCH"
        status_label = "Thiếu Check-Out"
        matrix_code = "Q"
    elif early_minutes > 0 and net_hours < full_min_h:
        status = "EARLY_LEAVE"
        status_label = f"Về sớm ({early_minutes}p)"
        matrix_code = "S"
    elif net_hours >= ot_thresh_h + 0.5:
        status = "OVERTIME"
        status_label = "Làm thêm giờ (OT)"
        matrix_code = "OT"
    else:
        status = "ON_TIME"
        status_label = "Đúng giờ" if work_credit >= 1.0 else "Làm nửa ngày (0.5 công)"
        matrix_code = "X" if work_credit >= 1.0 else "N"

    return {
        "check_in": check_in_str,
        "check_out": check_out_str,
        "first_door": first_log.door_name if first_log else "HR Bổ sung",
        "last_door": (last_log.door_name if len(day_logs) > 1 and last_log else ("HR Bổ sung" if adjustment and adjustment.custom_check_out else None)),
        "gross_hours": gross_hours,
        "net_hours": net_hours,
        "overtime_hours": ot_hours,
        "work_credit": work_credit,
        "punch_count": len(day_logs),
        "avg_confidence": avg_conf,
        "status": status,
        "status_label": status_label,
        "matrix_code": matrix_code,
        "late_minutes": late_minutes,
        "early_minutes": early_minutes,
        "adjustment": adjustment,
        "adjustment_label": adj_label,
    }


def _query_active_users(db: Session, department: Optional[str] = None, search: Optional[str] = None) -> List[User]:
    q = db.query(User).filter(User.status == "ACTIVE", User.is_deleted == False)
    if department and department.strip() and department.upper() != "ALL":
        q = q.filter(User.department.ilike(f"%{department.strip()}%"))
    if search and search.strip():
        pat = f"%{search.strip()}%"
        q = q.filter((User.full_name.ilike(pat)) | (User.employee_id.ilike(pat)))
    return q.order_by(User.employee_id.asc()).all()


def _query_granted_logs(db: Session, start_utc: datetime, end_utc: datetime) -> List[AccessLog]:
    return (
        db.query(AccessLog)
        .filter(
            AccessLog.timestamp >= start_utc,
            AccessLog.timestamp < end_utc,
            AccessLog.result == "GRANTED",
            AccessLog.employee_id.isnot(None),
        )
        .order_by(AccessLog.timestamp.asc())
        .all()
    )


def _query_adjustments_map(
    db: Session, start_iso: str, end_iso: str
) -> Dict[Tuple[str, str], AttendanceAdjustment]:
    ensure_attendance_schema(db.get_bind())
    rows = (
        db.query(AttendanceAdjustment)
        .filter(
            AttendanceAdjustment.work_date >= start_iso,
            AttendanceAdjustment.work_date <= end_iso,
        )
        .all()
    )
    return {(r.employee_id, r.work_date): r for r in rows}


def _build_department_breakdown(rows: List[Dict[str, Any]], key_mode: str) -> List[Dict[str, Any]]:
    """Aggregate department-level attendance KPIs for daily or period views."""
    depts: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        dept = r["department"] or "Chưa phân ban"
        d = depts.setdefault(
            dept,
            {
                "department": dept,
                "employees": 0,
                "present_count": 0,
                "on_time_count": 0,
                "late_count": 0,
                "absent_count": 0,
                "work_credits": 0.0,
                "late_minutes": 0,
                "overtime_hours": 0.0,
                "rate_sum": 0.0,
            },
        )
        d["employees"] += 1
        if key_mode == "daily":
            if r["status"] not in ("ABSENT", "WEEKEND", "UNPAID_LEAVE"):
                d["present_count"] += 1
            if r["status"] in ("ON_TIME", "OVERTIME", "EXCUSED"):
                d["on_time_count"] += 1
            if r["status"] == "LATE":
                d["late_count"] += 1
            if r["status"] == "ABSENT":
                d["absent_count"] += 1
            d["work_credits"] += float(r.get("work_credit", 0.0))
            d["late_minutes"] += int(r.get("late_minutes", 0))
        else:
            d["present_count"] += int(r.get("present_days", 0))
            d["on_time_count"] += int(r.get("on_time_days", 0))
            d["late_count"] += int(r.get("late_days", 0))
            d["absent_count"] += int(r.get("absent_days", 0))
            d["work_credits"] += float(r.get("total_work_credits", 0.0))
            d["late_minutes"] += int(r.get("total_late_minutes", 0))
            d["overtime_hours"] += float(r.get("overtime_hours", 0.0))
            d["rate_sum"] += float(r.get("attendance_rate", 0.0))

    result: List[Dict[str, Any]] = []
    for d in depts.values():
        emp_n = max(1, d["employees"])
        if key_mode == "daily":
            att_rate = round((d["present_count"] / emp_n) * 100.0, 1)
            punct_rate = round((d["on_time_count"] / max(1, d["present_count"])) * 100.0, 1) if d["present_count"] else 0.0
        else:
            att_rate = round(d["rate_sum"] / emp_n, 1)
            total_att = max(1, d["on_time_count"] + d["late_count"])
            punct_rate = round((d["on_time_count"] / total_att) * 100.0, 1) if (d["on_time_count"] + d["late_count"]) else 0.0
        result.append({
            "department": d["department"],
            "employees": d["employees"],
            "present_count": d["present_count"],
            "on_time_count": d["on_time_count"],
            "late_count": d["late_count"],
            "absent_count": d["absent_count"],
            "work_credits": round(d["work_credits"], 1),
            "late_minutes": d["late_minutes"],
            "overtime_hours": round(d["overtime_hours"], 2),
            "attendance_rate": att_rate,
            "punctuality_rate": punct_rate,
        })
    return sorted(result, key=lambda x: (-x["employees"], x["department"]))


def compute_daily_attendance(
    db: Session,
    target_date: dt_date,
    department: Optional[str] = None,
    status_filter: Optional[str] = None,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute realistic enterprise daily HR attendance report."""
    policy = get_hr_shift_policy(db)
    date_iso = target_date.strftime("%Y-%m-%d")
    day_start = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=VIETNAM_TIMEZONE).astimezone(timezone.utc)
    day_end = day_start + timedelta(days=1)

    users = _query_active_users(db, department=department, search=search)
    logs = _query_granted_logs(db, day_start, day_end)
    adj_map = _query_adjustments_map(db, date_iso, date_iso)

    logs_by_emp: Dict[str, List[AccessLog]] = {}
    for entry in logs:
        logs_by_emp.setdefault(entry.employee_id, []).append(entry)

    all_evaluated_dicts: List[Dict[str, Any]] = []
    filtered_records: List[Dict[str, Any]] = []

    present_count = 0
    on_time_count = 0
    late_count = 0
    absent_count = 0
    leave_or_excused_count = 0
    single_punch_count = 0
    total_work_credits = 0.0
    total_worked_hours = 0.0

    for staff in users:
        emp_logs = logs_by_emp.get(staff.employee_id, [])
        adj = adj_map.get((staff.employee_id, date_iso))
        ev = _evaluate_employee_day(emp_logs, target_date, policy, adjustment=adj)

        st = ev["status"]
        if st in ("ABSENT", "UNPAID_LEAVE"):
            absent_count += 1
        elif st == "WEEKEND":
            pass
        else:
            present_count += 1
            total_worked_hours += ev["net_hours"] if ev["net_hours"] > 0 else ev["gross_hours"]
            if st == "LATE":
                late_count += 1
            elif st == "EXCUSED":
                leave_or_excused_count += 1
                on_time_count += 1
            elif st == "SINGLE_PUNCH":
                single_punch_count += 1
                on_time_count += 1
            else:
                on_time_count += 1

        total_work_credits += ev["work_credit"]

        rec = {
            "employee_id": staff.employee_id,
            "name": staff.full_name,
            "department": staff.department or "Chưa phân ban",
            "position": staff.position or "Nhân viên",
            "date": date_iso,
            "check_in": ev["check_in"],
            "check_out": ev["check_out"],
            "first_door": ev["first_door"],
            "last_door": ev["last_door"],
            "working_hours": ev["gross_hours"],
            "net_working_hours": ev["net_hours"],
            "work_credit": ev["work_credit"],
            "punch_count": ev["punch_count"],
            "avg_confidence": ev["avg_confidence"],
            "shift_name": policy["shift_name"],
            "status": st,
            "status_label": ev["status_label"],
            "late_minutes": ev["late_minutes"],
            "early_minutes": ev["early_minutes"],
            "adjustment_id": adj.id if adj else None,
            "adjustment_type": adj.adjustment_type if adj else None,
            "adjustment_label": ev["adjustment_label"],
            "adjustment_reason": adj.reason if adj else None,
            "approved_by": adj.approved_by if adj else None,
        }
        all_evaluated_dicts.append(rec)

        if not status_filter or status_filter.upper() == "ALL" or st == status_filter.upper():
            filtered_records.append(rec)

    avg_hours = round(total_worked_hours / max(1, present_count), 1) if present_count > 0 else 0.0
    punctuality_rate = round((on_time_count / max(1, present_count)) * 100.0, 1) if present_count > 0 else 0.0

    summary = {
        "total_employees": len(users),
        "present_count": present_count,
        "on_time_count": on_time_count,
        "late_count": late_count,
        "absent_count": absent_count,
        "leave_or_excused_count": leave_or_excused_count,
        "single_punch_count": single_punch_count,
        "total_work_credits": round(total_work_credits, 1),
        "avg_working_hours": avg_hours,
        "punctuality_rate": punctuality_rate,
        "shift_name": policy["shift_name"],
        "work_start": policy["work_start"],
        "work_end": policy["work_end"],
        "grace_minutes": policy["grace_minutes"],
    }

    return {
        "date": date_iso,
        "is_weekend": target_date.isoweekday() not in set(policy["work_days"]),
        "policy": policy,
        "summary": summary,
        "department_breakdown": _build_department_breakdown(all_evaluated_dicts, "daily"),
        "records": filtered_records,
    }


def compute_attendance_summary_range(
    db: Session,
    start_d: dt_date,
    end_d: dt_date,
    department: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute multi-day / monthly HR time attendance & payroll credit rollup."""
    if end_d < start_d:
        start_d, end_d = end_d, start_d

    policy = get_hr_shift_policy(db)
    work_days_set = set(policy["work_days"])

    start_utc = datetime(start_d.year, start_d.month, start_d.day, 0, 0, 0, tzinfo=VIETNAM_TIMEZONE).astimezone(timezone.utc)
    end_utc = (datetime(end_d.year, end_d.month, end_d.day, 0, 0, 0, tzinfo=VIETNAM_TIMEZONE) + timedelta(days=1)).astimezone(timezone.utc)

    all_dates: List[dt_date] = []
    cur = start_d
    while cur <= end_d:
        all_dates.append(cur)
        cur += timedelta(days=1)
    scheduled_days = [d for d in all_dates if d.isoweekday() in work_days_set]
    standard_work_days = len(scheduled_days) if scheduled_days else len(all_dates)

    users = _query_active_users(db, department=department)
    logs = _query_granted_logs(db, start_utc, end_utc)
    adj_map = _query_adjustments_map(db, start_d.isoformat(), end_d.isoformat())

    emp_day_logs: Dict[str, Dict[dt_date, List[AccessLog]]] = {}
    for entry in logs:
        if not entry.employee_id or not entry.timestamp:
            continue
        local_dt = to_vn_time(entry.timestamp).date()
        emp_day_logs.setdefault(entry.employee_id, {}).setdefault(local_dt, []).append(entry)

    employee_rows: List[Dict[str, Any]] = []
    total_present_instances = 0
    total_on_time_instances = 0
    total_late_instances = 0
    total_leave_instances = 0
    total_single_punch_instances = 0
    total_worked_all = 0.0
    total_net_all = 0.0
    total_ot_all = 0.0
    total_credits_all = 0.0

    for u in users:
        day_map = emp_day_logs.get(u.employee_id, {})
        present_days = 0
        on_time_days = 0
        late_days = 0
        early_leave_days = 0
        overtime_days = 0
        single_punch_days = 0
        leave_days = 0
        total_late_minutes = 0
        total_early_minutes = 0
        total_hours = 0.0
        total_net_hours = 0.0
        overtime_hours = 0.0
        total_work_credits = 0.0

        for d in all_dates:
            day_logs = day_map.get(d, [])
            adj = adj_map.get((u.employee_id, d.isoformat()))
            if not day_logs and adj is None:
                continue

            ev = _evaluate_employee_day(day_logs, d, policy, adjustment=adj)
            st = ev["status"]
            if st in ("WEEKEND", "ABSENT", "UNPAID_LEAVE"):
                continue

            total_hours += ev["gross_hours"]
            total_net_hours += ev["net_hours"]
            overtime_hours += ev["overtime_hours"]
            total_work_credits += ev["work_credit"]
            total_late_minutes += ev["late_minutes"]
            total_early_minutes += ev["early_minutes"]

            if st == "EXCUSED":
                leave_days += 1
                present_days += 1
                on_time_days += 1
            else:
                present_days += 1
                if st == "LATE":
                    late_days += 1
                elif st == "EARLY_LEAVE":
                    early_leave_days += 1
                elif st == "OVERTIME":
                    overtime_days += 1
                    on_time_days += 1
                elif st == "SINGLE_PUNCH":
                    single_punch_days += 1
                    on_time_days += 1
                else:
                    on_time_days += 1

        absent_days = max(0, standard_work_days - present_days)
        attendance_rate = round((total_work_credits / max(1, standard_work_days)) * 100.0, 1)
        punctuality_rate = round((on_time_days / max(1, present_days)) * 100.0, 1) if present_days > 0 else 0.0

        total_present_instances += present_days
        total_on_time_instances += on_time_days
        total_late_instances += late_days
        total_leave_instances += leave_days
        total_single_punch_instances += single_punch_days
        total_worked_all += total_hours
        total_net_all += total_net_hours
        total_ot_all += overtime_hours
        total_credits_all += total_work_credits

        employee_rows.append({
            "employee_id": u.employee_id,
            "name": u.full_name,
            "department": u.department or "Chưa phân ban",
            "position": u.position or "Nhân viên",
            "standard_work_days": standard_work_days,
            "present_days": present_days,
            "total_work_credits": round(total_work_credits, 1),
            "on_time_days": on_time_days,
            "late_days": late_days,
            "total_late_minutes": total_late_minutes,
            "early_leave_days": early_leave_days,
            "total_early_minutes": total_early_minutes,
            "overtime_days": overtime_days,
            "single_punch_days": single_punch_days,
            "leave_days": leave_days,
            "absent_days": absent_days,
            "total_working_hours": round(total_hours, 2),
            "net_working_hours": round(total_net_hours, 2),
            "overtime_hours": round(overtime_hours, 2),
            "punctuality_rate": punctuality_rate,
            "attendance_rate": min(100.0, attendance_rate),
        })

    expected_total_slots = max(1, len(users) * standard_work_days)
    overall_rate = round((total_present_instances / expected_total_slots) * 100.0, 1) if users else 0.0
    overall_punctuality = (
        round((total_on_time_instances / max(1, total_present_instances)) * 100.0, 1)
        if total_present_instances > 0
        else 0.0
    )

    repeat_late_watchlist = [
        {
            "employee_id": r["employee_id"],
            "name": r["name"],
            "department": r["department"],
            "late_days": r["late_days"],
            "total_late_minutes": r["total_late_minutes"],
            "single_punch_days": r["single_punch_days"],
        }
        for r in employee_rows
        if r["late_days"] >= 2 or r["single_punch_days"] >= 2
    ]
    repeat_late_watchlist.sort(key=lambda x: (x["late_days"] * 10 + x["single_punch_days"]), reverse=True)

    return {
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "standard_work_days": standard_work_days,
        "policy": policy,
        "summary": {
            "total_employees": len(users),
            "total_present_days": total_present_instances,
            "total_work_credits": round(total_credits_all, 1),
            "total_late_days": total_late_instances,
            "total_leave_days": total_leave_instances,
            "total_single_punch_days": total_single_punch_instances,
            "total_working_hours": round(total_worked_all, 1),
            "total_net_working_hours": round(total_net_all, 1),
            "total_overtime_hours": round(total_ot_all, 1),
            "overall_attendance_rate": overall_rate,
            "overall_punctuality_rate": overall_punctuality,
        },
        "department_breakdown": _build_department_breakdown(employee_rows, "period"),
        "attention_watchlist": repeat_late_watchlist[:10],
        "records": employee_rows,
    }


def compute_monthly_matrix(
    db: Session,
    month_str: Optional[str] = None,
    department: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute Excel-like Monthly Timesheet Matrix (D1..D31) with cell codes & payroll credits."""
    today_vn = datetime.now(VIETNAM_TIMEZONE).date()
    try:
        y_str, m_str = (month_str or today_vn.strftime("%Y-%m")).split("-")
        year = int(y_str)
        month = int(m_str)
        if not (1 <= month <= 12):
            raise ValueError
    except Exception:
        year, month = today_vn.year, today_vn.month

    _, days_in_month = monthrange(year, month)
    start_d = dt_date(year, month, 1)
    end_d = dt_date(year, month, days_in_month)

    policy = get_hr_shift_policy(db)
    work_days_set = set(policy["work_days"])

    start_utc = datetime(year, month, 1, 0, 0, 0, tzinfo=VIETNAM_TIMEZONE).astimezone(timezone.utc)
    end_utc = (datetime(year, month, days_in_month, 0, 0, 0, tzinfo=VIETNAM_TIMEZONE) + timedelta(days=1)).astimezone(timezone.utc)

    users = _query_active_users(db, department=department)
    logs = _query_granted_logs(db, start_utc, end_utc)
    adj_map = _query_adjustments_map(db, start_d.isoformat(), end_d.isoformat())

    emp_day_logs: Dict[str, Dict[dt_date, List[AccessLog]]] = {}
    for entry in logs:
        if not entry.employee_id or not entry.timestamp:
            continue
        local_dt = to_vn_time(entry.timestamp).date()
        emp_day_logs.setdefault(entry.employee_id, {}).setdefault(local_dt, []).append(entry)

    day_headers: List[Dict[str, Any]] = []
    standard_work_days = 0
    for d_num in range(1, days_in_month + 1):
        d_obj = dt_date(year, month, d_num)
        is_wkd = d_obj.isoweekday() not in work_days_set
        if not is_wkd and d_obj <= today_vn:
            standard_work_days += 1
        elif not is_wkd and year * 100 + month < today_vn.year * 100 + today_vn.month:
            standard_work_days += 1
        day_headers.append({
            "day": d_num,
            "iso_date": d_obj.isoformat(),
            "weekday": WEEKDAY_LABELS_VN[d_obj.weekday()],
            "is_weekend": is_wkd,
            "is_future": d_obj > today_vn,
        })

    if standard_work_days == 0:
        standard_work_days = sum(1 for h in day_headers if not h["is_weekend"])

    matrix_rows: List[Dict[str, Any]] = []
    for u in users:
        day_map = emp_day_logs.get(u.employee_id, {})
        cells: List[Dict[str, Any]] = []
        total_credit = 0.0
        late_days = 0
        absent_days = 0
        leave_days = 0
        ot_hours = 0.0

        for h in day_headers:
            d_obj = dt_date.fromisoformat(h["iso_date"])
            day_logs = day_map.get(d_obj, [])
            adj = adj_map.get((u.employee_id, h["iso_date"]))

            if h["is_future"] and not day_logs and adj is None:
                cells.append({
                    "day": h["day"],
                    "iso_date": h["iso_date"],
                    "code": "T7" if d_obj.isoweekday() == 6 else ("CN" if d_obj.isoweekday() == 7 else ""),
                    "status": "FUTURE",
                    "work_credit": 0.0,
                    "check_in": None,
                    "check_out": None,
                    "note": None,
                })
                continue

            ev = _evaluate_employee_day(day_logs, d_obj, policy, adjustment=adj)
            st = ev["status"]
            if st == "LATE":
                late_days += 1
            elif st == "ABSENT":
                absent_days += 1
            elif st == "EXCUSED":
                leave_days += 1
            total_credit += ev["work_credit"]
            ot_hours += ev["overtime_hours"]

            cells.append({
                "day": h["day"],
                "iso_date": h["iso_date"],
                "code": ev["matrix_code"],
                "status": st,
                "work_credit": ev["work_credit"],
                "check_in": ev["check_in"][:5] if ev["check_in"] else None,
                "check_out": ev["check_out"][:5] if ev["check_out"] else None,
                "note": ev["status_label"],
                "adjustment_type": adj.adjustment_type if adj else None,
            })

        matrix_rows.append({
            "employee_id": u.employee_id,
            "name": u.full_name,
            "department": u.department or "Chưa phân ban",
            "position": u.position or "Nhân viên",
            "standard_work_days": standard_work_days,
            "total_work_credits": round(total_credit, 1),
            "late_days": late_days,
            "leave_days": leave_days,
            "absent_days": absent_days,
            "overtime_hours": round(ot_hours, 2),
            "cells": cells,
        })

    return {
        "month": f"{year:04d}-{month:02d}",
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "days_in_month": days_in_month,
        "standard_work_days": standard_work_days,
        "policy": policy,
        "day_headers": day_headers,
        "rows": matrix_rows,
    }


def get_employee_daily_timeline(
    db: Session,
    employee_id: str,
    target_date: dt_date,
) -> Dict[str, Any]:
    """Return all Face ID punch events + evaluated attendance + active adjustment for one employee."""
    policy = get_hr_shift_policy(db)
    date_iso = target_date.strftime("%Y-%m-%d")
    day_start = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=VIETNAM_TIMEZONE).astimezone(timezone.utc)
    day_end = day_start + timedelta(days=1)

    staff = db.query(User).filter(User.employee_id == employee_id, User.is_deleted == False).first()
    all_logs = (
        db.query(AccessLog)
        .filter(
            AccessLog.employee_id == employee_id,
            AccessLog.timestamp >= day_start,
            AccessLog.timestamp < day_end,
        )
        .order_by(AccessLog.timestamp.asc())
        .all()
    )
    granted_logs = [l for l in all_logs if (l.result or "").upper() == "GRANTED"]
    adj_map = _query_adjustments_map(db, date_iso, date_iso)
    adj = adj_map.get((employee_id, date_iso))
    ev = _evaluate_employee_day(granted_logs, target_date, policy, adjustment=adj)

    punches = [
        {
            "id": l.id,
            "time": to_vn_time(l.timestamp).strftime("%H:%M:%S"),
            "door_name": l.door_name or "--",
            "camera_name": l.camera_name or "--",
            "result": l.result,
            "confidence": round(float(l.confidence), 1) if l.confidence is not None else 0.0,
            "liveness_passed": l.liveness_passed,
            "latency_ms": l.latency_ms,
            "relay_status": l.relay_status,
        }
        for l in all_logs
    ]

    return {
        "employee": {
            "employee_id": employee_id,
            "name": staff.full_name if staff else employee_id,
            "department": (staff.department if staff else None) or "Chưa phân ban",
            "position": (staff.position if staff else None) or "Nhân viên",
        },
        "date": date_iso,
        "policy": policy,
        "evaluation": {
            "check_in": ev["check_in"],
            "check_out": ev["check_out"],
            "gross_hours": ev["gross_hours"],
            "net_hours": ev["net_hours"],
            "overtime_hours": ev["overtime_hours"],
            "work_credit": ev["work_credit"],
            "status": ev["status"],
            "status_label": ev["status_label"],
            "late_minutes": ev["late_minutes"],
            "early_minutes": ev["early_minutes"],
        },
        "adjustment": {
            "id": adj.id,
            "adjustment_type": adj.adjustment_type,
            "adjustment_label": ADJUSTMENT_LABELS.get(adj.adjustment_type, adj.adjustment_type),
            "work_credit_override": adj.work_credit_override,
            "custom_check_in": adj.custom_check_in,
            "custom_check_out": adj.custom_check_out,
            "reason": adj.reason,
            "approved_by": adj.approved_by,
        }
        if adj
        else None,
        "punches": punches,
    }


def upsert_attendance_adjustment(
    db: Session,
    payload: Dict[str, Any],
    approved_by_name: str,
) -> Dict[str, Any]:
    """Create or update an HR attendance adjustment for an employee on a specific date."""
    ensure_attendance_schema(db.get_bind())
    emp_id = str(payload["employee_id"]).strip()
    work_date = str(payload["work_date"]).strip()
    adj_type = str(payload["adjustment_type"]).strip().upper()
    if adj_type not in ADJUSTMENT_LABELS:
        adj_type = "FORGOT_PUNCH"

    existing = (
        db.query(AttendanceAdjustment)
        .filter(AttendanceAdjustment.employee_id == emp_id, AttendanceAdjustment.work_date == work_date)
        .first()
    )
    if existing:
        existing.adjustment_type = adj_type
        existing.work_credit_override = payload.get("work_credit_override")
        existing.custom_check_in = payload.get("custom_check_in") or None
        existing.custom_check_out = payload.get("custom_check_out") or None
        existing.reason = payload.get("reason") or ""
        existing.approved_by = approved_by_name
        db.commit()
        db.refresh(existing)
        rec = existing
    else:
        rec = AttendanceAdjustment(
            employee_id=emp_id,
            work_date=work_date,
            adjustment_type=adj_type,
            work_credit_override=payload.get("work_credit_override"),
            custom_check_in=payload.get("custom_check_in") or None,
            custom_check_out=payload.get("custom_check_out") or None,
            reason=payload.get("reason") or "",
            approved_by=approved_by_name,
        )
        db.add(rec)
        db.commit()
        db.refresh(rec)

    return {
        "id": rec.id,
        "employee_id": rec.employee_id,
        "work_date": rec.work_date,
        "adjustment_type": rec.adjustment_type,
        "adjustment_label": ADJUSTMENT_LABELS.get(rec.adjustment_type, rec.adjustment_type),
        "work_credit_override": rec.work_credit_override,
        "custom_check_in": rec.custom_check_in,
        "custom_check_out": rec.custom_check_out,
        "reason": rec.reason,
        "approved_by": rec.approved_by,
    }


def delete_attendance_adjustment(db: Session, adj_id: str) -> bool:
    ensure_attendance_schema(db.get_bind())
    rec = db.query(AttendanceAdjustment).filter(AttendanceAdjustment.id == adj_id).first()
    if not rec:
        return False
    db.delete(rec)
    db.commit()
    return True
