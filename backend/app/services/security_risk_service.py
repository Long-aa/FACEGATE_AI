"""
Enterprise Physical Security Risk & Threat Intelligence Service for FaceGate AI.
Computes SOC Security Posture Score (0-100), risk grade, automated threat anomaly detection
(after-hours access, brute-force repeated denies, anti-spoofing attacks, hardware blind spots),
hourly/daily threat trends, unresolved P1/P2 backlog, and prioritized SOC recommendations.
"""
from __future__ import annotations

from datetime import date as dt_date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from app.models.access_log import AccessLog
from app.models.alert import Alert
from app.models.camera import Camera
from app.models.door import Door
from app.models.site import Zone

VIETNAM_TIMEZONE = timezone(timedelta(hours=7))


def _to_vn_time(ts: Optional[datetime]) -> datetime:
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


def _is_after_hours(ts: Optional[datetime]) -> bool:
    """Flag activity outside enterprise core hours (22:00..05:59 UTC+7 or Sunday)."""
    if ts is None:
        return False
    vn = _to_vn_time(ts)
    return vn.hour >= 22 or vn.hour < 6 or vn.isoweekday() == 7


def _compute_posture(
    open_p1: int,
    open_p2: int,
    sla_breached: int,
    forced_entries: int,
    spoof_attempts: int,
    brute_force_count: int,
    after_hours_count: int,
    offline_doors: int,
    offline_cameras: int,
) -> Dict[str, Any]:
    """Transparent 0-100 Security Posture Score & Grade aligned with SOC severity weights."""
    score = 100
    deductions: List[Dict[str, Any]] = []

    def _deduct(label: str, count: int, unit_pts: int, max_pts: int) -> None:
        nonlocal score
        if count <= 0:
            return
        pts = min(max_pts, count * unit_pts)
        score -= pts
        deductions.append({"label": label, "count": count, "points": -pts})

    _deduct("Sự cố Khẩn cấp P1 chưa đóng", open_p1, 15, 35)
    _deduct("Sự cố P2 chưa đóng", open_p2, 6, 18)
    _deduct("Sự cố quá hạn SLA xử lý", sla_breached, 5, 15)
    _deduct("Phá khóa / Cạy cửa vật lý", forced_entries, 10, 25)
    _deduct("Tấn công giả mạo sinh trắc (Spoof)", spoof_attempts, 6, 18)
    _deduct("Nghi vấn dò quyền liên tiếp (>=3 lần từ chối)", brute_force_count, 5, 15)
    _deduct("Truy cập nhạy cảm ngoài giờ hành chính", after_hours_count, 3, 12)
    _deduct("Cửa / Bộ điều khiển đang Offline", offline_doors, 6, 18)
    _deduct("Camera AI đang mất kết nối (Điểm mù)", offline_cameras, 5, 15)

    score = max(0, min(100, score))
    if score >= 90:
        grade, risk_level, status_label = "A", "LOW", "An toàn ổn định"
    elif score >= 75:
        grade, risk_level, status_label = "B", "MODERATE", "Cần theo dõi"
    elif score >= 55:
        grade, risk_level, status_label = "C", "HIGH", "Rủi ro an ninh cao"
    elif score >= 35:
        grade, risk_level, status_label = "D", "CRITICAL", "Nguy cơ nghiêm trọng"
    else:
        grade, risk_level, status_label = "F", "CRITICAL", "Báo động đỏ toàn hệ thống"

    return {
        "score": score,
        "grade": grade,
        "risk_level": risk_level,
        "status_label": status_label,
        "deductions": deductions,
    }


def compute_security_risk_report(
    db: Session,
    range_type: str,
    resolve_window_fn: Callable[[str, Optional[str], Optional[str]], Tuple[Optional[datetime], datetime, Any, Any, str, str, str]],
    resolve_door_ids_fn: Callable[..., Optional[Set[str]]],
    classify_result_fn: Callable[[Optional[str]], str],
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    site_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Aggregate enterprise Security Risk, Anomaly Insights, Trends, and SOC Recommendations."""
    start_utc, end_utc, _, _, norm_range, start_label, end_label = resolve_window_fn(
        range_type, start_date, end_date
    )
    allowed_door_ids = resolve_door_ids_fn(db, site_id=site_id)

    all_doors = db.query(Door).filter(Door.is_deleted == False).all()
    all_zones = db.query(Zone).filter(Zone.is_deleted == False).all()
    all_cameras = db.query(Camera).filter(Camera.is_deleted == False).all()
    door_by_id = {d.id: d for d in all_doors}
    zone_by_id = {z.id: z for z in all_zones}

    alert_q = db.query(Alert)
    log_q = db.query(AccessLog)
    if start_utc is not None:
        alert_q = alert_q.filter(Alert.timestamp >= start_utc)
        log_q = log_q.filter(AccessLog.timestamp >= start_utc)
    alert_q = alert_q.filter(Alert.timestamp < end_utc)
    log_q = log_q.filter(AccessLog.timestamp < end_utc)

    if allowed_door_ids is not None:
        if len(allowed_door_ids) == 0:
            alerts: List[Alert] = []
            logs: List[AccessLog] = []
        else:
            alerts = alert_q.filter(Alert.door_id.in_(list(allowed_door_ids))).all()
            logs = log_q.filter(AccessLog.door_id.in_(list(allowed_door_ids))).all()
    else:
        alerts = alert_q.all()
        logs = log_q.all()

    cat_counts: Dict[str, int] = {}
    res_counts: Dict[str, int] = {}
    door_risk: Dict[str, Dict[str, Any]] = {}
    zone_risk: Dict[str, Dict[str, Any]] = {
        z.id: {
            "zone_id": z.id,
            "zone_name": z.name,
            "security_level": z.security_level,
            "alerts_count": 0,
            "p1_count": 0,
            "denied_count": 0,
            "spoof_count": 0,
        }
        for z in all_zones
        if not site_id or site_id.upper() == "ALL" or z.site_id == site_id
    }
    denied_emp_map: Dict[str, Dict[str, Any]] = {}
    brute_door_map: Dict[str, Dict[str, Any]] = {}

    p1_count = 0
    p2_count = 0
    open_alerts_count = 0
    open_p1 = 0
    open_p2 = 0
    sla_breached_count = 0
    forced_entries = 0
    held_open_events = 0
    spoof_attempts = 0
    unauthorized_attempts = 0
    unknown_detections = 0

    after_hours_events: List[Dict[str, Any]] = []
    spoofing_events: List[Dict[str, Any]] = []
    unresolved_critical_incidents: List[Dict[str, Any]] = []

    hour_slots: Dict[int, Dict[str, int]] = {
        h: {"alerts": 0, "denied": 0, "spoof": 0, "forced": 0, "total": 0}
        for h in range(0, 24, 2)
    }
    day_buckets: Dict[dt_date, Dict[str, int]] = {}
    now_utc = datetime.now(timezone.utc)

    def _get_door_entry(d_id: Optional[str], d_name: Optional[str]) -> Dict[str, Any]:
        key = d_name or (door_by_id[d_id].name if d_id and d_id in door_by_id else "Không xác định")
        z_lvl = "STANDARD"
        if d_id and d_id in door_by_id and door_by_id[d_id].zone_id in zone_by_id:
            z_lvl = zone_by_id[door_by_id[d_id].zone_id].security_level
        return door_risk.setdefault(
            key,
            {
                "door_name": key,
                "security_level": z_lvl,
                "alerts_count": 0,
                "forced_count": 0,
                "held_count": 0,
                "denied_count": 0,
                "unknown_count": 0,
                "spoof_count": 0,
                "risk_score": 0,
            },
        )

    for a in alerts:
        prio = (a.priority or "P3").upper()
        if prio == "P1":
            p1_count += 1
        elif prio == "P2":
            p2_count += 1

        is_closed = (a.status or "").upper() in ("RESOLVED", "FALSE_POSITIVE")
        is_breached = False
        if not is_closed:
            open_alerts_count += 1
            if prio == "P1":
                open_p1 += 1
            elif prio == "P2":
                open_p2 += 1
            due = _to_utc_aware(a.resolve_due_at)
            if (due and now_utc > due) or (a.escalation_level or 0) > 0 or (a.status or "").upper() == "ESCALATED":
                sla_breached_count += 1
                is_breached = True

            if prio in ("P1", "P2"):
                ts_utc = _to_utc_aware(a.timestamp)
                age_min = int(max(0, (now_utc - ts_utc).total_seconds() // 60)) if ts_utc else 0
                unresolved_critical_incidents.append({
                    "id": a.id,
                    "alert_type": a.alert_type,
                    "priority": prio,
                    "door_name": a.door_name or a.location,
                    "location": a.location,
                    "status": a.status,
                    "age_minutes": age_min,
                    "sla_breached": is_breached,
                    "assigned_to": a.assigned_to or "Chưa phân công",
                    "snapshot_url": a.snapshot_url,
                    "timestamp": a.timestamp.isoformat() if a.timestamp else None,
                })

        cat = a.category or "ACCESS_VIOLATION"
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        if a.resolution_code:
            res_counts[a.resolution_code] = res_counts.get(a.resolution_code, 0) + 1

        atype_u = (a.alert_type or "").upper()
        d_entry = _get_door_entry(a.door_id, a.door_name or a.location)
        d_entry["alerts_count"] += 1
        is_forced = "FORCED" in atype_u or "PHÁ KHÓA" in atype_u or "CẠY" in atype_u
        if is_forced:
            forced_entries += 1
            d_entry["forced_count"] += 1
            d_entry["risk_score"] += 5
        elif "HELD" in atype_u or "GIỮ CỬA" in atype_u:
            held_open_events += 1
            d_entry["held_count"] += 1
            d_entry["risk_score"] += 2
        elif "SPOOF" in atype_u or "GIẢ MẠO" in atype_u:
            d_entry["risk_score"] += 5
        else:
            d_entry["risk_score"] += 2

        if a.door_id and a.door_id in door_by_id and door_by_id[a.door_id].zone_id in zone_risk:
            zr = zone_risk[door_by_id[a.door_id].zone_id]
            zr["alerts_count"] += 1
            if prio == "P1":
                zr["p1_count"] += 1

        if a.timestamp:
            vn_dt = _to_vn_time(a.timestamp)
            sl = (vn_dt.hour // 2) * 2
            hour_slots[sl]["alerts"] += 1
            hour_slots[sl]["total"] += 1
            if is_forced:
                hour_slots[sl]["forced"] += 1
            dbk = day_buckets.setdefault(vn_dt.date(), {"alerts": 0, "denied": 0, "spoof": 0, "critical": 0})
            dbk["alerts"] += 1
            if prio == "P1":
                dbk["critical"] += 1

    for lg in logs:
        res_u = (lg.result or "").strip().upper()
        cls = classify_result_fn(res_u)
        z_lvl = "STANDARD"
        if lg.door_id and lg.door_id in door_by_id and door_by_id[lg.door_id].zone_id in zone_by_id:
            z_lvl = zone_by_id[door_by_id[lg.door_id].zone_id].security_level

        # Detect sensitive after-hours activity (even GRANTED in HIGH_SECURITY/VAULT, or any failed attempt 22h-06h)
        if lg.timestamp and _is_after_hours(lg.timestamp):
            if cls != "granted" or z_lvl in ("VAULT", "HIGH_SECURITY", "RESTRICTED"):
                after_hours_events.append({
                    "time": _to_vn_time(lg.timestamp).strftime("%d/%m %H:%M:%S"),
                    "timestamp": lg.timestamp.isoformat(),
                    "user_name": lg.user_name or lg.employee_id or "Người lạ (Unknown)",
                    "employee_id": lg.employee_id,
                    "door_name": lg.door_name or "--",
                    "security_level": z_lvl,
                    "result": res_u,
                })

        if cls == "granted":
            continue

        d_entry = _get_door_entry(lg.door_id, lg.door_name)
        is_spoof = res_u in ("SPOOF_ATTEMPT", "LIVENESS_FAILED", "SPOOF_DETECTED") or lg.liveness_passed is False
        if is_spoof:
            spoof_attempts += 1
            d_entry["spoof_count"] += 1
            d_entry["risk_score"] += 5
            spoofing_events.append({
                "time": _to_vn_time(lg.timestamp).strftime("%d/%m %H:%M:%S") if lg.timestamp else "--",
                "door_name": lg.door_name or "--",
                "camera_name": lg.camera_name or "--",
                "user_name": lg.user_name or lg.employee_id or "Đối tượng chưa xác định",
                "confidence": round(float(lg.confidence), 1) if lg.confidence is not None else 0.0,
                "result": res_u,
            })

        if res_u in ("UNAUTHORIZED", "ACCESS_DENIED"):
            unauthorized_attempts += 1

        if cls == "denied":
            d_entry["denied_count"] += 1
            d_entry["risk_score"] += 2
            door_key = lg.door_name or (door_by_id[lg.door_id].name if lg.door_id and lg.door_id in door_by_id else "Không xác định")
            b_door = brute_door_map.setdefault(door_key, {"target": door_key, "kind": "Cửa kiểm soát", "attempts": 0, "last_time": None})
            b_door["attempts"] += 1
            b_door["last_time"] = lg.timestamp.isoformat() if lg.timestamp else b_door["last_time"]

            if lg.employee_id:
                de = denied_emp_map.setdefault(
                    lg.employee_id,
                    {
                        "employee_id": lg.employee_id,
                        "user_name": lg.user_name or lg.employee_id,
                        "department": lg.department or "Chưa phân ban",
                        "denied_count": 0,
                        "last_attempt": None,
                    },
                )
                de["denied_count"] += 1
                cur_ts = _to_utc_aware(lg.timestamp)
                prev_ts = _to_utc_aware(de["last_attempt"])
                if prev_ts is None or (cur_ts and cur_ts > prev_ts):
                    de["last_attempt"] = lg.timestamp
        elif cls == "unknown":
            unknown_detections += 1
            d_entry["unknown_count"] += 1
            d_entry["risk_score"] += 1

        if lg.door_id and lg.door_id in door_by_id and door_by_id[lg.door_id].zone_id in zone_risk:
            zr = zone_risk[door_by_id[lg.door_id].zone_id]
            if cls == "denied":
                zr["denied_count"] += 1
            if is_spoof:
                zr["spoof_count"] += 1

        if lg.timestamp:
            vn_dt = _to_vn_time(lg.timestamp)
            sl = (vn_dt.hour // 2) * 2
            if cls == "denied":
                hour_slots[sl]["denied"] += 1
                hour_slots[sl]["total"] += 1
            if is_spoof:
                hour_slots[sl]["spoof"] += 1
            dbk = day_buckets.setdefault(vn_dt.date(), {"alerts": 0, "denied": 0, "spoof": 0, "critical": 0})
            if cls == "denied":
                dbk["denied"] += 1
            if is_spoof:
                dbk["spoof"] += 1

    # Hardware Blind Spots (Offline Doors & Offline Cameras in filtered site)
    offline_doors: List[Dict[str, Any]] = []
    offline_cameras: List[Dict[str, Any]] = []
    for d in all_doors:
        if allowed_door_ids is not None and d.id not in allowed_door_ids:
            continue
        if (d.status or "").upper() != "ONLINE":
            z_lvl = zone_by_id[d.zone_id].security_level if d.zone_id in zone_by_id else "STANDARD"
            offline_doors.append({"kind": "DOOR", "name": d.name, "location": d.location, "security_level": z_lvl, "status": d.status})
    for c in all_cameras:
        if allowed_door_ids is not None and c.door_id and c.door_id not in allowed_door_ids:
            continue
        if (c.status or "").upper() != "ONLINE":
            z_lvl = "STANDARD"
            if c.door_id and c.door_id in door_by_id and door_by_id[c.door_id].zone_id in zone_by_id:
                z_lvl = zone_by_id[door_by_id[c.door_id].zone_id].security_level
            offline_cameras.append({"kind": "CAMERA", "name": c.name, "location": c.location, "security_level": z_lvl, "status": c.status})
    hardware_blind_spots = offline_doors + offline_cameras

    # Brute force suspects (>= 3 denied attempts)
    brute_force_suspects: List[Dict[str, Any]] = []
    for emp in denied_emp_map.values():
        if emp["denied_count"] >= 3:
            brute_force_suspects.append({
                "target": f"{emp['user_name']} ({emp['employee_id']})",
                "kind": f"Nhân sự · {emp['department']}",
                "attempts": emp["denied_count"],
                "last_time": emp["last_attempt"].isoformat() if emp["last_attempt"] else None,
            })
    for dr in brute_door_map.values():
        if dr["attempts"] >= 3:
            brute_force_suspects.append(dr)
    brute_force_suspects.sort(key=lambda x: x["attempts"], reverse=True)

    # Dynamic SOC Recommendations
    recommendations: List[Dict[str, str]] = []
    if open_p1 > 0:
        recommendations.append({
            "priority": "HIGH",
            "title": f"Xử lý ngay {open_p1} cảnh báo Khẩn cấp P1 đang mở",
            "detail": "Kiểm tra ảnh chụp hiện trường, khóa cửa từ xa và đóng hồ sơ SLA tại Trung tâm Cảnh báo.",
            "action_path": "/alerts",
            "action_label": "Mở Cảnh báo",
        })
    if offline_cameras or offline_doors:
        recommendations.append({
            "priority": "HIGH",
            "title": f"Khắc phục {len(offline_cameras)} Camera & {len(offline_doors)} Cửa mất kết nối",
            "detail": "Thiết bị Offline tạo điểm mù giám sát tại chốt kiểm soát. Kiểm tra nguồn & luồng RTSP ngay.",
            "action_path": "/cameras" if offline_cameras else "/doors",
            "action_label": "Kiểm tra Thiết bị",
        })
    if spoof_attempts > 0:
        recommendations.append({
            "priority": "HIGH",
            "title": f"Phát hiện {spoof_attempts} lượt giả mạo sinh trắc học (Spoof)",
            "detail": "Tăng cường tuần tra bảo vệ tại điểm quét bị tấn công ảnh/video và đối chiếu nhật ký ra vào.",
            "action_path": "/access-logs",
            "action_label": "Xem Nhật ký",
        })
    if brute_force_suspects:
        recommendations.append({
            "priority": "MEDIUM",
            "title": f"Rà soát {len(brute_force_suspects)} đối tượng/cửa bị từ chối liên tiếp",
            "detail": "Có thể do cấu hình Access Rule hết hạn hoặc nhân sự cố tình vào khu vực không được cấp phép.",
            "action_path": "/doors",
            "action_label": "Kiểm tra Phân quyền",
        })
    if after_hours_events:
        recommendations.append({
            "priority": "MEDIUM",
            "title": f"Ghi nhận {len(after_hours_events)} lượt truy cập nhạy cảm ngoài giờ (22h–06h)",
            "detail": "Đối chiếu lịch tăng ca/công tác đã duyệt với nhật ký vào khu vực Vault / High Security.",
            "action_path": "/access-logs",
            "action_label": "Đối chiếu Ca đêm",
        })
    if not recommendations:
        recommendations.append({
            "priority": "LOW",
            "title": "Hệ thống an ninh vận hành ổn định",
            "detail": "Không phát hiện sự cố P1 tồn đọng hay điểm mù thiết bị. Duy trì rà soát định kỳ SLA.",
            "action_path": "/alerts",
            "action_label": "Xem SLA SOC",
        })

    posture = _compute_posture(
        open_p1=open_p1,
        open_p2=open_p2,
        sla_breached=sla_breached_count,
        forced_entries=forced_entries,
        spoof_attempts=spoof_attempts,
        brute_force_count=len(brute_force_suspects),
        after_hours_count=len(after_hours_events),
        offline_doors=len(offline_doors),
        offline_cameras=len(offline_cameras),
    )

    resolved_count = max(0, len(alerts) - open_alerts_count)
    resolution_rate = round((resolved_count / len(alerts)) * 100.0, 1) if alerts else 100.0

    top_risk_doors = sorted(door_risk.values(), key=lambda x: x["risk_score"], reverse=True)[:10]
    alerts_by_category = sorted([{"category": k, "count": v} for k, v in cat_counts.items()], key=lambda x: x["count"], reverse=True)
    alerts_by_resolution = sorted([{"resolution_code": k, "count": v} for k, v in res_counts.items()], key=lambda x: x["count"], reverse=True)
    zone_matrix = sorted(
        list(zone_risk.values()),
        key=lambda x: (x["p1_count"] * 5 + x["alerts_count"] + x["denied_count"] + x["spoof_count"] * 3),
        reverse=True,
    )
    frequent_denied_users = sorted(
        [{**u, "last_attempt": u["last_attempt"].isoformat() if u["last_attempt"] else None} for u in denied_emp_map.values()],
        key=lambda x: x["denied_count"],
        reverse=True,
    )[:10]
    unresolved_critical_incidents.sort(key=lambda x: (0 if x["priority"] == "P1" else 1, -x["age_minutes"]))

    risk_trend_by_hour = [{"label": f"{h:02d}:00", **hour_slots[h]} for h in range(0, 24, 2)]
    risk_trend_timeline = [
        {"date": d_k.strftime("%d/%m"), **day_buckets[d_k]}
        for d_k in sorted(day_buckets.keys())
    ]

    return {
        "range": norm_range,
        "start_date": start_label,
        "end_date": end_label,
        "security_posture": posture,
        "summary": {
            "total_alerts": len(alerts),
            "unresolved_alerts": open_alerts_count,
            "resolution_rate": resolution_rate,
            "sla_breached_count": sla_breached_count,
            "p1_count": p1_count,
            "p2_count": p2_count,
            "forced_entries": forced_entries,
            "held_open_events": held_open_events,
            "spoof_attempts": spoof_attempts,
            "unauthorized_attempts": unauthorized_attempts,
            "unknown_detections": unknown_detections,
            "after_hours_events": len(after_hours_events),
            "brute_force_count": len(brute_force_suspects),
            "hardware_offline_count": len(hardware_blind_spots),
        },
        "top_risk_doors": top_risk_doors,
        "alerts_by_category": alerts_by_category,
        "alerts_by_resolution": alerts_by_resolution,
        "zone_risk_matrix": zone_matrix,
        "frequent_denied_users": frequent_denied_users,
        "risk_trend_by_hour": risk_trend_by_hour,
        "risk_trend_timeline": risk_trend_timeline,
        "anomaly_insights": {
            "after_hours_events": after_hours_events[:15],
            "brute_force_suspects": brute_force_suspects[:10],
            "spoofing_events": spoofing_events[:15],
            "hardware_blind_spots": hardware_blind_spots,
            "unresolved_critical_incidents": unresolved_critical_incidents[:15],
        },
        "recommendations": recommendations,
    }
