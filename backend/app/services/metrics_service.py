"""
Prometheus-compatible Observability & Metrics Service for FaceGate AI (Phase 4).
Exposes HTTP request counters, latency, recognition decisions, open alerts by P1..P4,
door/camera status gauges, and WebSocket connection counts without external dependencies.
"""
from __future__ import annotations

from collections import defaultdict
import threading
import time
from typing import Dict, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.access_log import AccessLog
from app.models.alert import Alert
from app.models.camera import Camera
from app.models.door import Door
from app.models.site import Site, Zone
from app.websocket.manager import ws_manager


class MetricsRegistry:
    def __init__(self) -> None:
        self._start_time = time.monotonic()
        self._lock = threading.Lock()
        self._http_requests: Dict[Tuple[str, str, int], int] = defaultdict(int)
        self._http_duration_sum: float = 0.0
        self._http_duration_count: int = 0

    def record_http_request(self, method: str, path: str, status_code: int, duration_seconds: float) -> None:
        clean_path = path.split("?")[0]
        with self._lock:
            self._http_requests[(method.upper(), clean_path, int(status_code))] += 1
            self._http_duration_sum += max(0.0, float(duration_seconds))
            self._http_duration_count += 1

    def render_prometheus_text(self, db: Session) -> str:
        lines = []
        uptime = round(time.monotonic() - self._start_time, 2)

        lines.append("# HELP facegate_process_uptime_seconds Process uptime in seconds")
        lines.append("# TYPE facegate_process_uptime_seconds gauge")
        lines.append(f"facegate_process_uptime_seconds {uptime}")

        lines.append("# HELP facegate_ws_active_connections Active WebSocket clients")
        lines.append("# TYPE facegate_ws_active_connections gauge")
        lines.append(f"facegate_ws_active_connections {len(ws_manager.active_connections)}")

        lines.append("# HELP facegate_http_requests_total Total HTTP requests processed")
        lines.append("# TYPE facegate_http_requests_total counter")
        with self._lock:
            for (method, path, code), count in sorted(self._http_requests.items()):
                lines.append(
                    f'facegate_http_requests_total{{method="{method}",path="{path}",status="{code}"}} {count}'
                )
            lines.append("# HELP facegate_http_request_duration_seconds_sum Cumulative HTTP request duration")
            lines.append("# TYPE facegate_http_request_duration_seconds_sum counter")
            lines.append(f"facegate_http_request_duration_seconds_sum {self._http_duration_sum:.6f}")
            lines.append("# HELP facegate_http_request_duration_seconds_count Total HTTP requests timed")
            lines.append("# TYPE facegate_http_request_duration_seconds_count counter")
            lines.append(f"facegate_http_request_duration_seconds_count {self._http_duration_count}")

        # DB live gauges & counters
        lines.append("# HELP facegate_alerts_open Open security alerts grouped by priority")
        lines.append("# TYPE facegate_alerts_open gauge")
        open_by_prio = (
            db.query(Alert.priority, func.count(Alert.id))
            .filter(Alert.status.notin_(["RESOLVED", "FALSE_POSITIVE"]))
            .group_by(Alert.priority)
            .all()
        )
        prio_map = {p or "P3": int(c) for p, c in open_by_prio}
        for prio in ("P1", "P2", "P3", "P4"):
            lines.append(f'facegate_alerts_open{{priority="{prio}"}} {prio_map.get(prio, 0)}')

        escalated_open = (
            db.query(Alert)
            .filter(Alert.status == "ESCALATED")
            .count()
        )
        lines.append("# HELP facegate_alerts_escalated_open Currently escalated alerts")
        lines.append("# TYPE facegate_alerts_escalated_open gauge")
        lines.append(f"facegate_alerts_escalated_open {escalated_open}")

        lines.append("# HELP facegate_recognition_total Total recognition logs grouped by result")
        lines.append("# TYPE facegate_recognition_total counter")
        rec_counts = (
            db.query(AccessLog.result, func.count(AccessLog.id))
            .group_by(AccessLog.result)
            .all()
        )
        for res_name, cnt in rec_counts:
            lines.append(f'facegate_recognition_total{{result="{res_name or "UNKNOWN"}"}} {int(cnt)}')

        lines.append("# HELP facegate_doors_total Managed doors by lock status")
        lines.append("# TYPE facegate_doors_total gauge")
        door_counts = (
            db.query(Door.lock_status, func.count(Door.id))
            .filter(Door.is_deleted == False)
            .group_by(Door.lock_status)
            .all()
        )
        for lock_st, cnt in door_counts:
            lines.append(f'facegate_doors_total{{lock_status="{lock_st or "Locked"}"}} {int(cnt)}')

        lines.append("# HELP facegate_cameras_total Managed cameras by operational status")
        lines.append("# TYPE facegate_cameras_total gauge")
        cam_counts = (
            db.query(Camera.status, func.count(Camera.id))
            .filter(Camera.is_deleted == False)
            .group_by(Camera.status)
            .all()
        )
        for st, cnt in cam_counts:
            lines.append(f'facegate_cameras_total{{status="{st or "Offline"}"}} {int(cnt)}')

        sites_count = db.query(Site).filter(Site.is_deleted == False).count()
        zones_count = db.query(Zone).filter(Zone.is_deleted == False).count()
        lines.append("# HELP facegate_sites_total Active enterprise sites")
        lines.append("# TYPE facegate_sites_total gauge")
        lines.append(f"facegate_sites_total {sites_count}")
        lines.append("# HELP facegate_zones_total Active security zones")
        lines.append("# TYPE facegate_zones_total gauge")
        lines.append(f"facegate_zones_total {zones_count}")

        return "\n".join(lines) + "\n"


metrics_registry = MetricsRegistry()
