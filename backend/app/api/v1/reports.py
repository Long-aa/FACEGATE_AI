"""
Enterprise Reports & BI Analytics API endpoints for FaceGate AI.

Provides:
- Multi-dimensional traffic, AI quality, hardware health & period-over-period comparisons
  strictly aligned to Vietnam local time (UTC+7) with Site / Department / Door / Custom Date filters.
- Daily First-IN / Last-OUT & Range/Monthly HR Time Attendance reports + UTF-8 BOM CSV exports.
- Deep Security & Threat Risk analytics across Doors, Security Zones, Categories & Resolutions.
- P1-P4 SOC SLA Compliance analytics & CSV exports.
"""
from __future__ import annotations

import csv
from datetime import date as dt_date, datetime, timedelta, timezone
import io
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.security import require_permission
from app.core.utils import sanitize_csv_cell
from app.database.session import get_db
from app.models.access_log import AccessLog
from app.models.alert import Alert
from app.models.camera import Camera
from app.models.door import Door
from app.models.site import Site, Zone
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
from app.services.hr_attendance_service import (
    compute_attendance_summary_range,
    compute_daily_attendance,
    compute_monthly_matrix,
    delete_attendance_adjustment,
    get_employee_daily_timeline,
    get_hr_shift_policy,
    save_hr_shift_policy,
    upsert_attendance_adjustment,
)
from app.services.security_risk_service import compute_security_risk_report

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
VIETNAM_UTC_OFFSET_HOURS = 7
VIETNAM_TIMEZONE = timezone(timedelta(hours=VIETNAM_UTC_OFFSET_HOURS))

TOP_USERS_LIMIT = 10

DENIED_RESULTS = {"DENIED", "ACCESS_DENIED", "UNAUTHORIZED", "SPOOF_ATTEMPT", "LIVENESS_FAILED", "SPOOF_DETECTED", "INACTIVE_USER"}
UNKNOWN_RESULTS = {"UNKNOWN", "LOW CONF", "LOW_CONFIDENCE", "MANUAL_VERIFY", "MULTIPLE_FACES"}

router = APIRouter()


def _to_vn_time(ts: Optional[datetime]) -> datetime:
    """Convert naive or aware datetime to Vietnam local timezone (UTC+7)."""
    if ts is None:
        return datetime.now(VIETNAM_TIMEZONE)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(VIETNAM_TIMEZONE)


def _to_utc_aware(ts: Optional[datetime]) -> Optional[datetime]:
    if ts is None:
        return None
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def _classify_result(result: Optional[str]) -> str:
    res = (result or "").strip().upper()
    if res in ("GRANTED", "AUTHORIZED"):
        return "granted"
    if res in DENIED_RESULTS:
        return "denied"
    if res in UNKNOWN_RESULTS:
        return "unknown"
    return "unknown"


def _resolve_report_window(
    range_type: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Tuple[Optional[datetime], datetime, Optional[datetime], Optional[datetime], str, str, str]:
    """
    Resolve UTC query bounds aligned to Vietnam calendar days (UTC+7).
    Returns: (start_utc, end_utc, prev_start_utc, prev_end_utc, norm_range, start_label, end_label)
    """
    now_vn = datetime.now(VIETNAM_TIMEZONE)
    now_utc = now_vn.astimezone(timezone.utc)
    r = (range_type or "today").strip().lower()

    if r == "custom" or (start_date and end_date):
        try:
            s_d = datetime.strptime(start_date, "%Y-%m-%d").date() if start_date else now_vn.date() - timedelta(days=6)
            e_d = datetime.strptime(end_date, "%Y-%m-%d").date() if end_date else now_vn.date()
            if e_d < s_d:
                s_d, e_d = e_d, s_d
            s_vn = datetime(s_d.year, s_d.month, s_d.day, 0, 0, 0, tzinfo=VIETNAM_TIMEZONE)
            e_vn = datetime(e_d.year, e_d.month, e_d.day, 0, 0, 0, tzinfo=VIETNAM_TIMEZONE) + timedelta(days=1)
            span = e_vn - s_vn
            s_utc = s_vn.astimezone(timezone.utc)
            e_utc = e_vn.astimezone(timezone.utc)
            return s_utc, e_utc, s_utc - span, s_utc, "custom", s_d.isoformat(), e_d.isoformat()
        except ValueError:
            r = "7days"

    if r == "all":
        return None, now_utc + timedelta(seconds=1), None, None, "all", "Toàn bộ", now_vn.date().isoformat()

    today_start_vn = now_vn.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow_start_vn = today_start_vn + timedelta(days=1)

    if r == "30days":
        start_vn = today_start_vn - timedelta(days=29)
        span = timedelta(days=30)
        s_utc = start_vn.astimezone(timezone.utc)
        e_utc = tomorrow_start_vn.astimezone(timezone.utc)
        return s_utc, e_utc, s_utc - span, s_utc, "30days", start_vn.date().isoformat(), today_start_vn.date().isoformat()

    if r == "7days":
        start_vn = today_start_vn - timedelta(days=6)
        span = timedelta(days=7)
        s_utc = start_vn.astimezone(timezone.utc)
        e_utc = tomorrow_start_vn.astimezone(timezone.utc)
        return s_utc, e_utc, s_utc - span, s_utc, "7days", start_vn.date().isoformat(), today_start_vn.date().isoformat()

    # Default: today (00:00 -> 24:00 UTC+7)
    s_utc = today_start_vn.astimezone(timezone.utc)
    e_utc = tomorrow_start_vn.astimezone(timezone.utc)
    return s_utc, e_utc, s_utc - timedelta(days=1), s_utc, "today", today_start_vn.date().isoformat(), today_start_vn.date().isoformat()


def _resolve_door_filter_ids(
    db: Session,
    site_id: Optional[str] = None,
    door_id: Optional[str] = None,
) -> Optional[Set[str]]:
    """Return allowed door_ids if site_id or door_id filter is active, else None."""
    allowed: Optional[Set[str]] = None
    if site_id and site_id.strip() and site_id.upper() != "ALL":
        zones = db.query(Zone).filter(Zone.site_id == site_id.strip(), Zone.is_deleted == False).all()
        z_ids = [z.id for z in zones]
        doors = db.query(Door).filter(Door.zone_id.in_(z_ids), Door.is_deleted == False).all() if z_ids else []
        allowed = {d.id for d in doors}
    if door_id and door_id.strip() and door_id.upper() != "ALL":
        d_set = {door_id.strip()}
        allowed = d_set if allowed is None else (allowed & d_set)
    return allowed


class HrShiftPolicyPayload(BaseModel):
    shift_name: Optional[str] = None
    work_start: Optional[str] = None
    work_end: Optional[str] = None
    grace_minutes: Optional[int] = None
    lunch_start: Optional[str] = None
    lunch_end: Optional[str] = None
    lunch_deduct_minutes: Optional[int] = None
    full_day_min_hours: Optional[float] = None
    half_day_min_hours: Optional[float] = None
    overtime_threshold_hours: Optional[float] = None
    work_days: Optional[List[int]] = None


class AttendanceAdjustmentPayload(BaseModel):
    employee_id: str
    work_date: str
    adjustment_type: str
    work_credit_override: Optional[float] = None
    custom_check_in: Optional[str] = None
    custom_check_out: Optional[str] = None
    reason: Optional[str] = None


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
@router.get("/summary", response_model=ReportSummaryOut)
def get_report_summary(
    range_type: str = Query("today", description="today, 7days, 30days, all, or custom"),
    start_date: Optional[str] = Query(None, description="Custom start YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="Custom end YYYY-MM-DD"),
    site_id: Optional[str] = Query(None, description="Filter by enterprise Site ID"),
    department: Optional[str] = Query(None, description="Filter by department name"),
    door_id: Optional[str] = Query(None, description="Filter by door ID"),
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Compute enterprise operational, AI quality & multi-site traffic analytics."""
    start_utc, end_utc, prev_start_utc, prev_end_utc, norm_range, start_label, end_label = _resolve_report_window(
        range_type, start_date, end_date
    )
    allowed_door_ids = _resolve_door_filter_ids(db, site_id=site_id, door_id=door_id)

    def _query_logs(s_bound: Optional[datetime], e_bound: datetime) -> List[AccessLog]:
        if allowed_door_ids is not None and len(allowed_door_ids) == 0:
            return []
        q = db.query(AccessLog)
        if s_bound is not None:
            q = q.filter(AccessLog.timestamp >= s_bound)
        q = q.filter(AccessLog.timestamp < e_bound)
        if allowed_door_ids is not None:
            q = q.filter(AccessLog.door_id.in_(list(allowed_door_ids)))
        if department and department.strip() and department.upper() != "ALL":
            q = q.filter(AccessLog.department.ilike(f"%{department.strip()}%"))
        return q.all()

    logs = _query_logs(start_utc, end_utc)
    total_access = len(logs)

    previous_total_access = 0
    if prev_start_utc is not None and prev_end_utc is not None:
        if not (allowed_door_ids is not None and len(allowed_door_ids) == 0):
            pq = db.query(AccessLog).filter(AccessLog.timestamp >= prev_start_utc, AccessLog.timestamp < prev_end_utc)
            if allowed_door_ids is not None:
                pq = pq.filter(AccessLog.door_id.in_(list(allowed_door_ids)))
            if department and department.strip() and department.upper() != "ALL":
                pq = pq.filter(AccessLog.department.ilike(f"%{department.strip()}%"))
            previous_total_access = pq.count()

    if previous_total_access > 0:
        growth_pct = round(((total_access - previous_total_access) / previous_total_access) * 100.0, 1)
    elif total_access > 0 and norm_range != "all":
        growth_pct = 100.0
    else:
        growth_pct = 0.0

    # Distribution & AI performance aggregation
    granted_count = 0
    denied_count = 0
    unauthorized_count = 0
    spoof_count = 0
    unknown_count = 0
    low_conf_count = 0

    confs: List[float] = []
    latencies: List[int] = []
    liveness_checked = 0
    liveness_passed = 0
    unique_emps: Set[str] = set()

    # Entity maps
    user_map: Dict[str, Dict[str, Any]] = {}
    door_map: Dict[str, Dict[str, Any]] = {}
    cam_map: Dict[str, Dict[str, Any]] = {}
    dept_map: Dict[str, Dict[str, Any]] = {}

    # Load Site/Zone lookup for doors
    all_doors = db.query(Door).filter(Door.is_deleted == False).all()
    all_zones = db.query(Zone).filter(Zone.is_deleted == False).all()
    all_sites = db.query(Site).filter(Site.is_deleted == False).all()
    zone_by_id = {z.id: z for z in all_zones}
    site_by_id = {s.id: s for s in all_sites}
    door_by_id = {d.id: d for d in all_doors}

    site_stats: Dict[str, Dict[str, Any]] = {
        s.id: {"site_id": s.id, "code": s.code, "name": s.name, "count": 0, "granted": 0, "denied": 0}
        for s in all_sites
    }
    zone_stats: Dict[str, Dict[str, Any]] = {
        z.id: {"zone_id": z.id, "code": z.code, "name": z.name, "security_level": z.security_level, "count": 0, "granted": 0, "denied": 0}
        for z in all_zones
    }

    for entry in logs:
        res_upper = (entry.result or "").strip().upper()
        cls = _classify_result(res_upper)
        if cls == "granted":
            granted_count += 1
        elif cls == "denied":
            denied_count += 1
            if res_upper in ("UNAUTHORIZED", "ACCESS_DENIED"):
                unauthorized_count += 1
            if res_upper in ("SPOOF_ATTEMPT", "LIVENESS_FAILED", "SPOOF_DETECTED"):
                spoof_count += 1
        else:
            unknown_count += 1
            if res_upper in ("LOW CONF", "LOW_CONFIDENCE", "MANUAL_VERIFY"):
                low_conf_count += 1

        if entry.confidence is not None and entry.confidence > 0:
            confs.append(float(entry.confidence))
        if entry.latency_ms is not None and entry.latency_ms > 0:
            latencies.append(int(entry.latency_ms))
        if entry.liveness_passed is not None:
            liveness_checked += 1
            if entry.liveness_passed:
                liveness_passed += 1

        if entry.employee_id and cls == "granted":
            unique_emps.add(entry.employee_id)

        if entry.employee_id:
            u_item = user_map.setdefault(
                entry.employee_id,
                {
                    "employee_id": entry.employee_id,
                    "full_name": entry.user_name or entry.employee_id,
                    "department": entry.department or "Chưa phân ban",
                    "access_count": 0,
                    "granted_count": 0,
                    "denied_count": 0,
                    "last_access": None,
                },
            )
            u_item["access_count"] += 1
            if cls == "granted":
                u_item["granted_count"] += 1
            elif cls == "denied":
                u_item["denied_count"] += 1
            if entry.timestamp:
                cur_ts = _to_utc_aware(entry.timestamp)
                prev_ts = _to_utc_aware(u_item["last_access"])
                if prev_ts is None or (cur_ts and cur_ts > prev_ts):
                    u_item["last_access"] = entry.timestamp

        # By Door
        d_label = entry.door_name or (door_by_id[entry.door_id].name if entry.door_id in door_by_id else None)
        if d_label:
            d_item = door_map.setdefault(
                d_label,
                {"name": d_label, "count": 0, "granted": 0, "denied": 0, "unknown": 0},
            )
            d_item["count"] += 1
            d_item[cls] += 1

        # By Camera
        if entry.camera_name:
            c_item = cam_map.setdefault(
                entry.camera_name,
                {"name": entry.camera_name, "count": 0, "granted": 0, "denied": 0, "unknown": 0},
            )
            c_item["count"] += 1
            c_item[cls] += 1

        # By Department
        dept_label = (entry.department or "").strip() or "Khách / Chưa phân ban"
        dp_item = dept_map.setdefault(
            dept_label,
            {"name": dept_label, "count": 0, "granted": 0, "denied": 0, "unknown": 0},
        )
        dp_item["count"] += 1
        dp_item[cls] += 1

        # By Site & Zone
        if entry.door_id and entry.door_id in door_by_id:
            door_obj = door_by_id[entry.door_id]
            if door_obj.zone_id and door_obj.zone_id in zone_by_id:
                z_obj = zone_by_id[door_obj.zone_id]
                z_stat = zone_stats[z_obj.id]
                z_stat["count"] += 1
                if cls == "granted":
                    z_stat["granted"] += 1
                elif cls == "denied":
                    z_stat["denied"] += 1
                if z_obj.site_id in site_stats:
                    s_stat = site_stats[z_obj.site_id]
                    s_stat["count"] += 1
                    if cls == "granted":
                        s_stat["granted"] += 1
                    elif cls == "denied":
                        s_stat["denied"] += 1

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
        unauthorized_count=unauthorized_count,
        spoof_count=spoof_count,
    )

    # Traffic time-series in Vietnam local timezone (UTC+7)
    traffic_points: List[TrafficDataPoint] = []
    if norm_range == "today":
        slots: Dict[int, Dict[str, int]] = {h: {"value": 0, "granted": 0, "denied": 0, "unknown": 0} for h in range(0, 24, 2)}
        for entry in logs:
            if not entry.timestamp:
                continue
            vn_dt = _to_vn_time(entry.timestamp)
            slot_h = (vn_dt.hour // 2) * 2
            cls = _classify_result(entry.result)
            slots[slot_h]["value"] += 1
            slots[slot_h][cls] += 1
        for h in range(0, 24, 2):
            s = slots[h]
            traffic_points.append(
                TrafficDataPoint(label=f"{h:02d}:00", value=s["value"], granted=s["granted"], denied=s["denied"], unknown=s["unknown"])
            )
    else:
        # Build day list cleanly in UTC+7
        if start_utc is not None:
            s_vn_date = start_utc.astimezone(VIETNAM_TIMEZONE).date()
            e_vn_date = (end_utc - timedelta(seconds=1)).astimezone(VIETNAM_TIMEZONE).date()
        else:
            ts_list = [_to_vn_time(e.timestamp).date() for e in logs if e.timestamp]
            s_vn_date = min(ts_list) if ts_list else datetime.now(VIETNAM_TIMEZONE).date() - timedelta(days=6)
            e_vn_date = datetime.now(VIETNAM_TIMEZONE).date()

        total_days = max(1, (e_vn_date - s_vn_date).days + 1)
        if total_days <= 14:
            day_buckets: Dict[dt_date, Dict[str, int]] = {}
            cur_d = s_vn_date
            while cur_d <= e_vn_date:
                day_buckets[cur_d] = {"value": 0, "granted": 0, "denied": 0, "unknown": 0}
                cur_d += timedelta(days=1)
            for entry in logs:
                if not entry.timestamp:
                    continue
                d_key = _to_vn_time(entry.timestamp).date()
                if d_key in day_buckets:
                    cls = _classify_result(entry.result)
                    day_buckets[d_key]["value"] += 1
                    day_buckets[d_key][cls] += 1
            for d_key in sorted(day_buckets.keys()):
                b = day_buckets[d_key]
                lbl = d_key.strftime("%d/%m")
                traffic_points.append(
                    TrafficDataPoint(label=lbl, value=b["value"], granted=b["granted"], denied=b["denied"], unknown=b["unknown"])
                )
        else:
            bucket_count = 10
            bucket_days = max(1, (total_days + bucket_count - 1) // bucket_count)
            bucket_list: List[Tuple[dt_date, dt_date, Dict[str, int]]] = []
            cur_d = s_vn_date
            while cur_d <= e_vn_date:
                b_end = min(e_vn_date, cur_d + timedelta(days=bucket_days - 1))
                bucket_list.append((cur_d, b_end, {"value": 0, "granted": 0, "denied": 0, "unknown": 0}))
                cur_d = b_end + timedelta(days=1)
            for entry in logs:
                if not entry.timestamp:
                    continue
                d_key = _to_vn_time(entry.timestamp).date()
                for b_start, b_end, b_counts in bucket_list:
                    if b_start <= d_key <= b_end:
                        cls = _classify_result(entry.result)
                        b_counts["value"] += 1
                        b_counts[cls] += 1
                        break
            for b_start, b_end, b_counts in bucket_list:
                lbl = b_end.strftime("%d/%m")
                traffic_points.append(
                    TrafficDataPoint(label=lbl, value=b_counts["value"], granted=b_counts["granted"], denied=b_counts["denied"], unknown=b_counts["unknown"])
                )

    peak_pt = max(traffic_points, key=lambda p: p.value, default=None)
    peak_label = peak_pt.label if peak_pt and peak_pt.value > 0 else "--"
    peak_count = peak_pt.value if peak_pt else 0

    sorted_users = sorted(user_map.values(), key=lambda x: x["access_count"], reverse=True)[:TOP_USERS_LIMIT]
    top_users = [TopUserItem(**u) for u in sorted_users]

    by_door = sorted(
        [
            {
                **d,
                "pass_rate": round((d["granted"] / d["count"]) * 100.0, 1) if d["count"] > 0 else 0.0,
            }
            for d in door_map.values()
        ],
        key=lambda x: x["count"],
        reverse=True,
    )
    by_camera = sorted(list(cam_map.values()), key=lambda x: x["count"], reverse=True)
    by_department = sorted(
        [
            {
                **dp,
                "pass_rate": round((dp["granted"] / dp["count"]) * 100.0, 1) if dp["count"] > 0 else 0.0,
            }
            for dp in dept_map.values()
        ],
        key=lambda x: x["count"],
        reverse=True,
    )
    by_site = sorted(list(site_stats.values()), key=lambda x: x["count"], reverse=True)
    by_zone = sorted(list(zone_stats.values()), key=lambda x: x["count"], reverse=True)

    # AI Performance metrics
    avg_conf = round(sum(confs) / len(confs), 1) if confs else 0.0
    avg_lat = round(sum(latencies) / len(latencies), 1) if latencies else 0.0
    liv_rate = round((liveness_passed / liveness_checked) * 100.0, 1) if liveness_checked > 0 else 100.0
    ai_performance = {
        "avg_confidence": avg_conf,
        "avg_latency_ms": avg_lat,
        "liveness_pass_rate": liv_rate,
        "liveness_checked": liveness_checked,
        "spoof_blocked": spoof_count,
        "low_conf_count": low_conf_count,
    }

    # Security Alerts snapshot in same window
    alert_q = db.query(Alert)
    if start_utc is not None:
        alert_q = alert_q.filter(Alert.timestamp >= start_utc)
    alert_q = alert_q.filter(Alert.timestamp < end_utc)
    if allowed_door_ids is not None:
        alert_q = alert_q.filter(Alert.door_id.in_(list(allowed_door_ids))) if allowed_door_ids else alert_q.filter(Alert.id == "__none__")
    win_alerts = alert_q.all()
    security_snapshot = {
        "total_alerts": len(win_alerts),
        "open_alerts": sum(1 for a in win_alerts if a.status not in ("RESOLVED", "FALSE_POSITIVE")),
        "p1_alerts": sum(1 for a in win_alerts if (a.priority or "") == "P1"),
        "p2_alerts": sum(1 for a in win_alerts if (a.priority or "") == "P2"),
        "escalated_alerts": sum(1 for a in win_alerts if (a.escalation_level or 0) > 0 or a.status == "ESCALATED"),
    }

    # Device health snapshot
    all_cams = db.query(Camera).filter(Camera.is_deleted == False).all()
    device_health = {
        "online_doors": sum(1 for d in all_doors if (d.status or "").upper() == "ONLINE"),
        "total_doors": len(all_doors),
        "online_cameras": sum(1 for c in all_cams if (c.status or "").upper() == "ONLINE"),
        "total_cameras": len(all_cams),
    }

    return ReportSummaryOut(
        range=norm_range,
        start_date=start_label,
        end_date=end_label,
        total_access=total_access,
        previous_total_access=previous_total_access,
        growth_pct=growth_pct,
        unique_employees=len(unique_emps),
        peak_label=peak_label,
        peak_count=peak_count,
        traffic=traffic_points,
        distribution=distribution,
        top_users=top_users,
        by_door=by_door,
        by_camera=by_camera,
        by_department=by_department,
        by_site=by_site,
        by_zone=by_zone,
        ai_performance=ai_performance,
        security_snapshot=security_snapshot,
        device_health=device_health,
    )


def _csv_writer(output: io.StringIO) -> Any:
    """Return a CSV writer wrapper that escapes Excel formula prefixes on every cell."""
    raw_writer = csv.writer(output)

    class _SafeCsvWriter:
        def writerow(self, row: List[Any]) -> Any:
            return raw_writer.writerow([sanitize_csv_cell(cell) for cell in row])

    return _SafeCsvWriter()


@router.get("/export")
def export_report_csv(
    range_type: str = Query("today"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    site_id: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    door_id: Optional[str] = Query(None),
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Response:
    """Export comprehensive operational, AI & multi-site report to UTF-8 BOM CSV for Excel."""
    summary = get_report_summary(range_type, start_date, end_date, site_id, department, door_id, current_user, db)

    output = io.StringIO()
    writer = _csv_writer(output)
    writer.writerow(["BÁO CÁO TỔNG HỢP AN NINH & VẬN HÀNH FACEGATE AI", f"Kỳ: {summary.start_date} -> {summary.end_date}"])
    writer.writerow([])

    writer.writerow(["CHỈ SỐ TỔNG HỢP & HIỆU NĂNG AI"])
    writer.writerow(["Tổng lượt truy cập", summary.total_access, f"So với kỳ trước: {summary.growth_pct:+.1f}% ({summary.previous_total_access} lượt)"])
    writer.writerow(["Cho phép (GRANTED)", summary.distribution.granted_count, f"{summary.distribution.granted_pct}%"])
    writer.writerow(["Từ chối (DENIED / UNAUTHORIZED / SPOOF)", summary.distribution.denied_count, f"{summary.distribution.denied_pct}%"])
    writer.writerow(["Người lạ (UNKNOWN)", summary.distribution.unknown_count, f"{summary.distribution.unknown_pct}%"])
    writer.writerow(["Độ tin cậy AI TB", f"{summary.ai_performance.get('avg_confidence', 0)}%", f"Độ trễ TB: {summary.ai_performance.get('avg_latency_ms', 0)} ms"])
    writer.writerow(["Tỷ lệ Liveness đạt", f"{summary.ai_performance.get('liveness_pass_rate', 100)}%", f"Chặn giả mạo: {summary.ai_performance.get('spoof_blocked', 0)}"])
    writer.writerow(["Cảnh báo trong kỳ", summary.security_snapshot.get("total_alerts", 0), f"P1: {summary.security_snapshot.get('p1_alerts', 0)} | Đang mở: {summary.security_snapshot.get('open_alerts', 0)}"])
    writer.writerow([])

    writer.writerow(["TOP NHÂN VIÊN RA VÀO NHIỀU NHẤT"])
    writer.writerow(["Mã Nhân Viên", "Họ Tên", "Phòng Ban", "Tổng Lượt", "Hợp Lệ", "Từ Chối"])
    for u in summary.top_users:
        writer.writerow([u.employee_id, u.full_name, u.department, u.access_count, u.granted_count, u.denied_count])
    writer.writerow([])

    writer.writerow(["THỐNG KÊ THEO PHÒNG BAN"])
    writer.writerow(["Phòng Ban", "Tổng Lượt", "Hợp Lệ", "Từ Chối", "Người Lạ", "Tỷ Lệ Đạt (%)"])
    for dp in summary.by_department:
        writer.writerow([dp["name"], dp["count"], dp["granted"], dp["denied"], dp["unknown"], dp["pass_rate"]])
    writer.writerow([])

    writer.writerow(["THỐNG KÊ THEO CỬA KIỂM SOÁT"])
    writer.writerow(["Tên Cửa", "Tổng Lượt", "Hợp Lệ", "Từ Chối", "Tỷ Lệ Đạt (%)"])
    for d in summary.by_door:
        writer.writerow([d["name"], d["count"], d["granted"], d["denied"], d["pass_rate"]])

    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=facegate_report_{summary.range}.csv"},
    )


@router.get("/attendance", response_model=AttendanceReportOut)
def get_daily_attendance(
    date: Optional[str] = Query(None, description="Target date YYYY-MM-DD (defaults to today)"),
    department: Optional[str] = Query(None, description="Filter by department"),
    status: Optional[str] = Query("ALL", description="Filter by status: ALL, ON_TIME, LATE, ABSENT, etc."),
    search: Optional[str] = Query(None, description="Search by employee ID or full name"),
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve enterprise daily HR time attendance records with shift policy & work credits."""
    if date:
        try:
            target_date = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            target_date = datetime.now(VIETNAM_TIMEZONE).date()
    else:
        target_date = datetime.now(VIETNAM_TIMEZONE).date()

    res = compute_daily_attendance(db, target_date, department=department, status_filter=status, search=search)

    return AttendanceReportOut(
        date=res["date"],
        is_weekend=res["is_weekend"],
        policy=res["policy"],
        summary=AttendanceSummary(**res["summary"]),
        department_breakdown=res["department_breakdown"],
        records=[AttendanceRecord(**r) for r in res["records"]],
    )


@router.get("/attendance/export")
def export_attendance_csv(
    date: Optional[str] = Query(None, description="Target date YYYY-MM-DD"),
    department: Optional[str] = Query(None),
    status: Optional[str] = Query("ALL"),
    search: Optional[str] = Query(None),
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Response:
    """Export Daily HR Attendance & Work Credit Report to UTF-8 BOM CSV."""
    if date:
        try:
            target_date = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            target_date = datetime.now(VIETNAM_TIMEZONE).date()
    else:
        target_date = datetime.now(VIETNAM_TIMEZONE).date()

    date_str = target_date.strftime("%Y-%m-%d")
    res = compute_daily_attendance(db, target_date, department=department, status_filter=status, search=search)
    s = res["summary"]

    output = io.StringIO()
    writer = _csv_writer(output)
    writer.writerow(["BẢNG CHẤM CÔNG NHẬN DIỆN KHUÔN MẶT - FACEGATE AI", f"Ngày: {date_str}", f"Ca: {s['shift_name']} ({s['work_start']}-{s['work_end']})"])
    writer.writerow([
        f"Tổng NV: {s['total_employees']}",
        f"Có mặt: {s['present_count']}",
        f"Đúng giờ: {s['on_time_count']}",
        f"Đi muộn: {s['late_count']}",
        f"Tổng công quy đổi: {s['total_work_credits']}",
        f"Giờ thực làm TB: {s['avg_working_hours']}h",
    ])
    writer.writerow([])
    writer.writerow([
        "Mã Nhân Viên", "Họ và Tên", "Phòng Ban", "Chức Vụ", "Ngày",
        "Giờ Vào", "Giờ Ra", "Cửa Check-In", "Cửa Check-Out",
        "Tổng Thời Gian (h)", "Thực Làm Trừ Trưa (h)", "Công Quy Đổi",
        "Số Lần Quét", "Trạng Thái", "Đi Muộn (phút)", "Về Sớm (phút)", "Giải Trình / Ghi Chú",
    ])

    for r in res["records"]:
        writer.writerow([
            r["employee_id"], r["name"], r["department"], r["position"], r["date"],
            r["check_in"] or "--:--", r["check_out"] or "--:--", r["first_door"] or "--", r["last_door"] or "--",
            f"{r['working_hours']:.2f}", f"{r['net_working_hours']:.2f}", f"{r['work_credit']:.1f}",
            r["punch_count"], r["status_label"], r["late_minutes"], r["early_minutes"],
            r["adjustment_reason"] or r["adjustment_label"] or "",
        ])

    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=cham_cong_{date_str}.csv"},
    )


@router.get("/attendance/summary", response_model=Dict[str, Any])
def get_attendance_period_summary(
    start_date: Optional[str] = Query(None, description="Start date YYYY-MM-DD (defaults to 1st of month)"),
    end_date: Optional[str] = Query(None, description="End date YYYY-MM-DD (defaults to today)"),
    department: Optional[str] = Query(None, description="Filter by department"),
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve multi-day / monthly HR time attendance & payroll credit rollup summary."""
    today_vn = datetime.now(VIETNAM_TIMEZONE).date()
    try:
        s_d = datetime.strptime(start_date, "%Y-%m-%d").date() if start_date else today_vn.replace(day=1)
    except ValueError:
        s_d = today_vn.replace(day=1)
    try:
        e_d = datetime.strptime(end_date, "%Y-%m-%d").date() if end_date else today_vn
    except ValueError:
        e_d = today_vn

    return compute_attendance_summary_range(db, s_d, e_d, department=department)


@router.get("/attendance/summary/export")
def export_attendance_period_csv(
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Response:
    """Export monthly / range HR payroll attendance summary to UTF-8 BOM CSV."""
    report = get_attendance_period_summary(start_date, end_date, department, current_user, db)
    output = io.StringIO()
    writer = _csv_writer(output)
    writer.writerow(["BẢNG TỔNG HỢP CÔNG TÍNH LƯƠNG THEO KỲ - FACEGATE AI", f"{report['start_date']} -> {report['end_date']}"])
    writer.writerow([
        f"Ngày công chuẩn: {report['standard_work_days']}",
        f"Tổng NV: {report['summary']['total_employees']}",
        f"Tổng công quy đổi: {report['summary']['total_work_credits']}",
        f"Tỷ lệ chuyên cần: {report['summary']['overall_attendance_rate']}%",
        f"Tỷ lệ đúng giờ: {report['summary']['overall_punctuality_rate']}%",
    ])
    writer.writerow([])
    writer.writerow([
        "Mã NV", "Họ và Tên", "Phòng Ban", "Chức Vụ", "Công Chuẩn", "Công Quy Đổi",
        "Ngày Có Mặt", "Đúng Giờ", "Đi Muộn (buổi)", "Tổng Phút Muộn", "Về Sớm (buổi)",
        "Phép / Giải Trình", "Vắng Không Phép", "Giờ Tại VP (h)", "Giờ Thực Làm (h)",
        "Giờ OT (h)", "Tỷ Lệ Đúng Giờ (%)", "Tỷ Lệ Chuyên Cần (%)",
    ])
    for r in report["records"]:
        writer.writerow([
            r["employee_id"], r["name"], r["department"], r["position"],
            r["standard_work_days"], r["total_work_credits"], r["present_days"],
            r["on_time_days"], r["late_days"], r["total_late_minutes"],
            r["early_leave_days"], r["leave_days"], r["absent_days"],
            r["total_working_hours"], r["net_working_hours"], r["overtime_hours"],
            r["punctuality_rate"], r["attendance_rate"],
        ])

    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=bang_cong_ky_{report['start_date']}_{report['end_date']}.csv"},
    )


@router.get("/attendance/matrix", response_model=Dict[str, Any])
def get_attendance_monthly_matrix(
    month: Optional[str] = Query(None, description="Month YYYY-MM"),
    department: Optional[str] = Query(None),
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Return D1..D31 monthly timesheet matrix for HR payroll review."""
    return compute_monthly_matrix(db, month_str=month, department=department)


@router.get("/attendance/matrix/export")
def export_attendance_matrix_csv(
    month: Optional[str] = Query(None, description="Month YYYY-MM"),
    department: Optional[str] = Query(None),
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Response:
    """Export Monthly D1..D31 Payroll Matrix to UTF-8 BOM CSV."""
    matrix = compute_monthly_matrix(db, month_str=month, department=department)
    output = io.StringIO()
    writer = _csv_writer(output)
    writer.writerow([f"BẢNG CÔNG MA TRẬN THÁNG {matrix['month']} - FACEGATE AI", f"Công chuẩn: {matrix['standard_work_days']}"])
    writer.writerow(["Quy ước: X=Đủ công | OT=Tăng ca | M=Đi muộn | S=Về sớm | Q=Thiếu Checkout | P=Phép/Giải trình | V=Vắng | T7/CN=Cuối tuần"])
    writer.writerow([])

    headers = ["Mã NV", "Họ và Tên", "Phòng Ban", "Công Chuẩn", "Công Quy Đổi", "Muộn", "Phép", "Vắng", "OT (h)"]
    headers += [f"{h['day']:02d}/{h['weekday']}" for h in matrix["day_headers"]]
    writer.writerow(headers)

    for row in matrix["rows"]:
        line = [
            row["employee_id"], row["name"], row["department"], row["standard_work_days"],
            row["total_work_credits"], row["late_days"], row["leave_days"], row["absent_days"], row["overtime_hours"],
        ]
        line += [c["code"] or "" for c in row["cells"]]
        writer.writerow(line)

    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=ma_tran_cong_{matrix['month']}.csv"},
    )


@router.get("/attendance/policy", response_model=Dict[str, Any])
def read_hr_shift_policy(
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Get configurable enterprise HR shift & attendance policy."""
    return get_hr_shift_policy(db)


@router.put("/attendance/policy", response_model=Dict[str, Any])
def update_hr_shift_policy(
    payload: HrShiftPolicyPayload,
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Any:
    """Update enterprise HR shift schedule, lunch break & credit thresholds."""
    return save_hr_shift_policy(db, payload.model_dump(exclude_none=True))


@router.get("/attendance/employee/{employee_id}", response_model=Dict[str, Any])
def read_employee_attendance_timeline(
    employee_id: str,
    date: Optional[str] = Query(None, description="Target date YYYY-MM-DD"),
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Get all Face ID scan punches & adjustment details for one employee on a date."""
    try:
        target_date = datetime.strptime(date, "%Y-%m-%d").date() if date else datetime.now(VIETNAM_TIMEZONE).date()
    except ValueError:
        target_date = datetime.now(VIETNAM_TIMEZONE).date()
    return get_employee_daily_timeline(db, employee_id, target_date)


@router.post("/attendance/adjustments", response_model=Dict[str, Any])
def create_or_update_adjustment(
    payload: AttendanceAdjustmentPayload,
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Any:
    """Create or update an HR attendance adjustment (leave, forgot punch, excused late)."""
    return upsert_attendance_adjustment(db, payload.model_dump(), approved_by_name=current_user.full_name)


@router.delete("/attendance/adjustments/{adj_id}", response_model=Dict[str, Any])
def remove_adjustment(
    adj_id: str,
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Any:
    """Delete an HR attendance adjustment record."""
    if not delete_attendance_adjustment(db, adj_id):
        raise HTTPException(status_code=404, detail="Không tìm thấy phiếu điều chỉnh công.")
    return {"success": True, "deleted_id": adj_id}


@router.get("/security-risk", response_model=Dict[str, Any])
def get_security_risk_report(
    range_type: str = Query("7days", description="today, 7days, 30days, all, custom"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    site_id: Optional[str] = Query(None),
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Return deep SOC Security Posture, Anomaly Intelligence & Threat Analytics."""
    return compute_security_risk_report(
        db,
        range_type,
        resolve_window_fn=_resolve_report_window,
        resolve_door_ids_fn=_resolve_door_filter_ids,
        classify_result_fn=_classify_result,
        start_date=start_date,
        end_date=end_date,
        site_id=site_id,
    )


@router.get("/security-risk/export")
def export_security_risk_csv(
    range_type: str = Query("7days"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    site_id: Optional[str] = Query(None),
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Response:
    """Export Enterprise Security & Threat Risk Report as UTF-8 BOM CSV."""
    rep = compute_security_risk_report(
        db,
        range_type,
        resolve_window_fn=_resolve_report_window,
        resolve_door_ids_fn=_resolve_door_filter_ids,
        classify_result_fn=_classify_result,
        start_date=start_date,
        end_date=end_date,
        site_id=site_id,
    )
    s = rep["summary"]
    p = rep["security_posture"]
    output = io.StringIO()
    writer = _csv_writer(output)
    writer.writerow(["BÁO CÁO PHÂN TÍCH RỦI RO & AN NINH SOC - FACEGATE AI", f"Kỳ: {rep['start_date']} -> {rep['end_date']}"])
    writer.writerow([
        f"Điểm An Ninh: {p['score']}/100 (Hạng {p['grade']} - {p['status_label']})",
        f"Tổng cảnh báo: {s['total_alerts']} (Đang mở: {s['unresolved_alerts']})",
        f"P1: {s['p1_count']}",
        f"Cạy cửa: {s['forced_entries']}",
        f"Giả mạo Spoof: {s['spoof_attempts']}",
        f"Ngoài giờ (22h-06h): {s['after_hours_events']}",
        f"Thiết bị Offline: {s['hardware_offline_count']}",
    ])
    writer.writerow([])
    writer.writerow(["TOP CỬA RỦI RO CAO NHẤT"])
    writer.writerow(["Tên Cửa", "Mức Zone", "Điểm Rủi Ro", "Số Cảnh Báo", "Cạy Cửa", "Giữ Lâu", "Spoof", "Từ Chối", "Người Lạ"])
    for d in rep["top_risk_doors"]:
        writer.writerow([
            d["door_name"], d["security_level"], d["risk_score"], d["alerts_count"],
            d["forced_count"], d["held_count"], d.get("spoof_count", 0), d["denied_count"], d["unknown_count"],
        ])
    writer.writerow([])
    writer.writerow(["MA TRẬN RỦI RO THEO SECURITY ZONE"])
    writer.writerow(["Zone", "Cấp Bảo Mật", "Tổng Cảnh Báo", "Cảnh Báo P1", "Truy Cập Từ Chối", "Giả Mạo Spoof"])
    for z in rep["zone_risk_matrix"]:
        writer.writerow([z["zone_name"], z["security_level"], z["alerts_count"], z["p1_count"], z["denied_count"], z["spoof_count"]])
    writer.writerow([])
    writer.writerow(["KHUYẾN NGHỊ KHẮC PHỤC SOC"])
    writer.writerow(["Mức Độ", "Khuyến Nghị", "Chi Tiết"])
    for rec in rep["recommendations"]:
        writer.writerow([rec["priority"], rec["title"], rec["detail"]])

    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=bao_cao_rui_ro_{rep['range']}.csv"},
    )


def _compute_sla_compliance_report(db: Session, range_type: str) -> Dict[str, Any]:
    """Compute Phase 4 SLA compliance breakdown across P1..P4 tiers."""
    now = datetime.now(timezone.utc)
    r = (range_type or "7days").lower()
    if r == "today":
        cutoff = now - timedelta(hours=24)
    elif r == "30days":
        cutoff = now - timedelta(days=30)
    elif r == "all":
        cutoff = None
    else:
        cutoff = now - timedelta(days=7)

    query = db.query(Alert)
    if cutoff is not None:
        query = query.filter(Alert.timestamp >= cutoff)
    items = query.all()

    tiers = []
    for prio in ("P1", "P2", "P3", "P4"):
        tier_items = [a for a in items if (a.priority or "P3") == prio]
        closed = [a for a in tier_items if a.status in ("RESOLVED", "FALSE_POSITIVE")]
        escalated = sum(1 for a in tier_items if (a.escalation_level or 0) > 0 or a.status == "ESCALATED")
        compliant = 0
        for a in closed:
            if a.resolve_due_at and a.resolved_at:
                due = a.resolve_due_at if a.resolve_due_at.tzinfo else a.resolve_due_at.replace(tzinfo=timezone.utc)
                res_at = a.resolved_at if a.resolved_at.tzinfo else a.resolved_at.replace(tzinfo=timezone.utc)
                if res_at <= due:
                    compliant += 1
            elif (a.escalation_level or 0) == 0:
                compliant += 1

        mttas = [a.mtta_seconds for a in tier_items if a.mtta_seconds is not None]
        mttrs = [a.mttr_seconds for a in closed if a.mttr_seconds is not None]
        tiers.append({
            "priority": prio,
            "total": len(tier_items),
            "open": len(tier_items) - len(closed),
            "resolved": len(closed),
            "escalated": escalated,
            "sla_compliant": compliant,
            "compliance_rate": round((compliant / len(closed)) * 100.0, 1) if closed else 100.0,
            "avg_mtta_seconds": round(sum(mttas) / len(mttas), 1) if mttas else None,
            "avg_mttr_seconds": round(sum(mttrs) / len(mttrs), 1) if mttrs else None,
        })

    total_closed = sum(t["resolved"] for t in tiers)
    total_compliant = sum(t["sla_compliant"] for t in tiers)
    overall_rate = round((total_compliant / total_closed) * 100.0, 1) if total_closed else 100.0

    return {
        "range": r,
        "generated_at": now.isoformat(),
        "total_incidents": len(items),
        "total_resolved": total_closed,
        "total_escalated": sum(t["escalated"] for t in tiers),
        "overall_compliance_rate": overall_rate,
        "tiers": tiers,
    }


@router.get("/sla-compliance", response_model=Dict[str, Any])
def get_sla_compliance_report(
    range_type: str = Query("7days", description="today, 7days, 30days, all"),
    current_user: User = Depends(require_permission("reports:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Return P1-P4 SOC SLA compliance analytics report."""
    return _compute_sla_compliance_report(db, range_type)


@router.get("/sla-compliance/export")
def export_sla_compliance_csv(
    range_type: str = Query("7days", description="today, 7days, 30days, all"),
    current_user: User = Depends(require_permission("reports:export")),
    db: Session = Depends(get_db),
) -> Response:
    """Export P1-P4 SLA Compliance Report as UTF-8 BOM CSV."""
    report = _compute_sla_compliance_report(db, range_type)
    output = io.StringIO()
    writer = _csv_writer(output)
    writer.writerow(["BÁO CÁO TUÂN THỦ SLA XỬ LÝ CẢNH BÁO - FACEGATE AI", f"Phạm vi: {report['range']}"])
    writer.writerow([f"Tổng sự cố: {report['total_incidents']}", f"Đã đóng: {report['total_resolved']}", f"Tỷ lệ đạt SLA: {report['overall_compliance_rate']}%"])
    writer.writerow([])
    writer.writerow(["Mức độ", "Tổng sự cố", "Đang mở", "Đã đóng", "Leo thang SLA", "Đạt SLA", "Tỷ lệ đạt (%)", "MTTA TB (s)", "MTTR TB (s)"])
    for t in report["tiers"]:
        writer.writerow([
            t["priority"],
            t["total"],
            t["open"],
            t["resolved"],
            t["escalated"],
            t["sla_compliant"],
            t["compliance_rate"],
            t["avg_mtta_seconds"] if t["avg_mtta_seconds"] is not None else "--",
            t["avg_mttr_seconds"] if t["avg_mttr_seconds"] is not None else "--",
        ])

    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=sla_compliance_{report['range']}.csv"},
    )
