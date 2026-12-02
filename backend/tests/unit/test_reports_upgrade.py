"""
Automated Tests for Enterprise Reports Upgrade:
- Vietnam local time (UTC+7) 00:00..23:59 slot accuracy (fixes missing 06:00-13:00 VN check-ins)
- Time window, Site, Department filters applied consistently to top_users, by_door, by_camera, by_department, by_site
- Denied distribution includes UNAUTHORIZED & SPOOF_ATTEMPT + AI performance metrics
- Deleted user exclusion in Daily Attendance & Monthly/Range Attendance Rollup accuracy
- Deep Security Risk Analytics (top risk doors, zone matrix, category & resolution counts)
- UTF-8 BOM verification across all 5 CSV export endpoints
"""
from __future__ import annotations

from datetime import date as dt_date, datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT_DIR = Path(__file__).resolve().parents[3]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.models.access_log import AccessLog  # noqa: E402
from app.models.face import Vector  # noqa: E402


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type, _compiler, **_kw):
    return "JSON"


@compiles(ARRAY, "sqlite")
def _compile_array_sqlite(_type, _compiler, **_kw):
    return "TEXT"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(_type, _compiler, **_kw):
    return "TEXT"


AccessLog.__table__.c.log_number.server_default = None
AccessLog.__table__.c.log_number.default = None

from app.core.security import get_current_user, get_current_user_or_service  # noqa: E402
from app.database.session import Base, get_db  # noqa: E402
from app.main import app as backend_app  # noqa: E402
from app.models.alert import Alert  # noqa: E402
from app.models.camera import Camera  # noqa: E402
from app.models.door import Door  # noqa: E402
from app.models.site import Site, Zone  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.alert_engine import (  # noqa: E402
    ensure_default_policies,
    ensure_phase2_alert_schema,
    ensure_phase4_enterprise_schema,
)

VN_TZ = timezone(timedelta(hours=7))


class EnterpriseReportsUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        ensure_phase2_alert_schema(self.engine)
        ensure_phase4_enterprise_schema(self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db = self.SessionLocal()
        ensure_default_policies(self.db)

        self.admin_user = User(
            id="rep-admin",
            employee_id="EMP-0001",
            email="admin@facegate.ai",
            full_name="Admin Reports",
            department="IT Security",
            role="ADMIN",
            status="ACTIVE",
            is_deleted=False,
        )
        self.staff_active = User(
            id="rep-staff-1",
            employee_id="EMP-0002",
            email="staff1@facegate.ai",
            full_name="Nguyen Van A",
            department="Engineering",
            role="STAFF",
            status="ACTIVE",
            is_deleted=False,
        )
        self.staff_deleted = User(
            id="rep-staff-del",
            employee_id="EMP-9999",
            email="deleted@facegate.ai",
            full_name="Deleted Staff",
            department="Engineering",
            role="STAFF",
            status="ACTIVE",
            is_deleted=True,
        )

        self.site_hn = Site(id="site-hn", code="HN-HQ", name="Trụ sở HN", status="ACTIVE", is_deleted=False)
        self.site_hcm = Site(id="site-hcm", code="HCM-BR", name="Chi nhánh HCM", status="ACTIVE", is_deleted=False)
        self.zone_vault = Zone(id="z-vault", site_id="site-hn", code="Z-VLT", name="Vault B2", security_level="VAULT", is_deleted=False)
        self.zone_std = Zone(id="z-std", site_id="site-hcm", code="Z-STD", name="Sảnh HCM", security_level="STANDARD", is_deleted=False)

        self.door_vault = Door(
            id="door-hn-vlt",
            door_code="D-VLT",
            name="Cửa Kho Vault",
            location="B2",
            door_type="restricted",
            zone_id="z-vault",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        self.door_hcm = Door(
            id="door-hcm-1",
            door_code="D-HCM",
            name="Cửa Chính HCM",
            location="Tầng 1",
            door_type="entrance",
            zone_id="z-std",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        self.cam_vault = Camera(
            id="cam-vlt",
            camera_code="CAM-VLT",
            name="Cam Vault B2",
            location="B2",
            door_id="door-hn-vlt",
            status="Online",
            is_deleted=False,
        )
        self.db.add_all([
            self.admin_user,
            self.staff_active,
            self.staff_deleted,
            self.site_hn,
            self.site_hcm,
            self.zone_vault,
            self.zone_std,
            self.door_vault,
            self.door_hcm,
            self.cam_vault,
        ])
        self.db.commit()

        def _override_get_db():
            session = self.SessionLocal()
            try:
                yield session
            finally:
                session.close()

        backend_app.dependency_overrides[get_db] = _override_get_db
        backend_app.dependency_overrides[get_current_user] = lambda: self.admin_user
        backend_app.dependency_overrides[get_current_user_or_service] = lambda: self.admin_user
        self.client = TestClient(backend_app)

    def tearDown(self) -> None:
        backend_app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def test_summary_utc7_slots_and_consistent_filters(self) -> None:
        now_vn = datetime.now(VN_TZ)
        # Morning 08:15 VN check-in today (01:15 UTC - previously missed by old 06:00 UTC filter!)
        today_0815_utc = now_vn.replace(hour=8, minute=15, second=0, microsecond=0).astimezone(timezone.utc)
        # Late evening 20:10 VN spoof attempt today on Vault door
        today_2010_utc = now_vn.replace(hour=20, minute=10, second=0, microsecond=0).astimezone(timezone.utc)
        # 20 days ago HCM log (must NOT leak into 'today' or '7days' top_users/by_door!)
        old_20d_utc = (now_vn - timedelta(days=20)).replace(hour=9, minute=0, second=0, microsecond=0).astimezone(timezone.utc)

        self.db.add_all([
            AccessLog(
                id="lg-1",
                log_number=1,
                timestamp=today_0815_utc,
                user_id=self.staff_active.id,
                employee_id=self.staff_active.employee_id,
                user_name=self.staff_active.full_name,
                department="Engineering",
                door_id=self.door_vault.id,
                door_name=self.door_vault.name,
                camera_id=self.cam_vault.id,
                camera_name=self.cam_vault.name,
                result="GRANTED",
                confidence=96.5,
                liveness_passed=True,
                latency_ms=82,
            ),
            AccessLog(
                id="lg-2",
                log_number=2,
                timestamp=today_2010_utc,
                user_id=None,
                employee_id=None,
                user_name="Unknown",
                department=None,
                door_id=self.door_vault.id,
                door_name=self.door_vault.name,
                camera_id=self.cam_vault.id,
                camera_name=self.cam_vault.name,
                result="SPOOF_ATTEMPT",
                confidence=42.0,
                liveness_passed=False,
                latency_ms=95,
            ),
            AccessLog(
                id="lg-old",
                log_number=3,
                timestamp=old_20d_utc,
                user_id=self.admin_user.id,
                employee_id=self.admin_user.employee_id,
                user_name=self.admin_user.full_name,
                department="IT Security",
                door_id=self.door_hcm.id,
                door_name=self.door_hcm.name,
                result="UNAUTHORIZED",
                confidence=88.0,
                liveness_passed=True,
                latency_ms=70,
            ),
        ])
        self.db.commit()

        # 1. Check today report -> 2 logs, 08:00 slot captures 08:15 VN check-in, old HCM door excluded
        resp_today = self.client.get("/api/v1/reports/summary?range_type=today")
        self.assertEqual(resp_today.status_code, 200, resp_today.text)
        data = resp_today.json()
        self.assertEqual(data["total_access"], 2)
        self.assertEqual(data["distribution"]["granted_count"], 1)
        self.assertEqual(data["distribution"]["denied_count"], 1)
        self.assertEqual(data["distribution"]["spoof_count"], 1)
        self.assertEqual(data["ai_performance"]["spoof_blocked"], 1)

        slot_08 = next((t for t in data["traffic"] if t["label"] == "08:00"), None)
        self.assertIsNotNone(slot_08)
        self.assertEqual(slot_08["granted"], 1)

        # Old 20-day-old door MUST NOT appear in today's by_door or top_users
        door_names_today = [d["name"] for d in data["by_door"]]
        self.assertIn("Cửa Kho Vault", door_names_today)
        self.assertNotIn("Cửa Chính HCM", door_names_today)
        self.assertEqual([u["employee_id"] for u in data["top_users"]], ["EMP-0002"])

        # 2. Check 30days + site_id=site-hcm filter -> isolates the HCM log only
        resp_hcm = self.client.get("/api/v1/reports/summary?range_type=30days&site_id=site-hcm")
        self.assertEqual(resp_hcm.status_code, 200)
        hcm = resp_hcm.json()
        self.assertEqual(hcm["total_access"], 1)
        self.assertEqual(hcm["distribution"]["unauthorized_count"], 1)
        self.assertEqual([d["name"] for d in hcm["by_door"]], ["Cửa Chính HCM"])

    def test_attendance_excludes_deleted_staff_and_monthly_rollup(self) -> None:
        # Use 3 consecutive weekdays in the past so standard_work_days is predictable
        d1 = datetime(2026, 11, 23, 8, 15, 0, tzinfo=VN_TZ)  # Mon: on time 08:15 -> 17:40 (9.42h -> OT)
        d1_out = datetime(2026, 11, 23, 17, 40, 0, tzinfo=VN_TZ)
        d2 = datetime(2026, 11, 24, 8, 45, 0, tzinfo=VN_TZ)  # Tue: 15m late (08:45 -> 17:30)
        d2_out = datetime(2026, 11, 24, 17, 30, 0, tzinfo=VN_TZ)
        # Wed 2026-11-25: absent

        self.db.add_all([
            AccessLog(id="att-1", log_number=10, timestamp=d1.astimezone(timezone.utc), employee_id="EMP-0002", door_id=self.door_vault.id, door_name="Cửa Kho Vault", result="GRANTED", confidence=95.0),
            AccessLog(id="att-2", log_number=11, timestamp=d1_out.astimezone(timezone.utc), employee_id="EMP-0002", door_id=self.door_vault.id, door_name="Cửa Kho Vault", result="GRANTED", confidence=95.0),
            AccessLog(id="att-3", log_number=12, timestamp=d2.astimezone(timezone.utc), employee_id="EMP-0002", door_id=self.door_vault.id, door_name="Cửa Kho Vault", result="GRANTED", confidence=95.0),
            AccessLog(id="att-4", log_number=13, timestamp=d2_out.astimezone(timezone.utc), employee_id="EMP-0002", door_id=self.door_vault.id, door_name="Cửa Kho Vault", result="GRANTED", confidence=95.0),
        ])
        self.db.commit()

        # Daily attendance for 2026-11-24 must exclude EMP-9999 (is_deleted=True) and flag EMP-0002 late 15m
        daily_resp = self.client.get("/api/v1/reports/attendance?date=2026-11-24")
        self.assertEqual(daily_resp.status_code, 200, daily_resp.text)
        daily = daily_resp.json()
        emp_ids = [r["employee_id"] for r in daily["records"]]
        self.assertNotIn("EMP-9999", emp_ids)
        emp2_daily = next(r for r in daily["records"] if r["employee_id"] == "EMP-0002")
        self.assertEqual(emp2_daily["status"], "LATE")
        self.assertEqual(emp2_daily["late_minutes"], 15)

        # Period rollup 2026-11-23 -> 2026-11-25 (3 standard workdays)
        sum_resp = self.client.get("/api/v1/reports/attendance/summary?start_date=2026-11-23&end_date=2026-11-25")
        self.assertEqual(sum_resp.status_code, 200, sum_resp.text)
        summary = sum_resp.json()
        self.assertEqual(summary["standard_work_days"], 3)
        emp2_sum = next(r for r in summary["records"] if r["employee_id"] == "EMP-0002")
        self.assertEqual(emp2_sum["present_days"], 2)
        self.assertEqual(emp2_sum["on_time_days"], 1)
        self.assertEqual(emp2_sum["late_days"], 1)
        self.assertEqual(emp2_sum["total_late_minutes"], 15)
        self.assertEqual(emp2_sum["absent_days"], 1)
        self.assertGreater(emp2_sum["overtime_hours"], 1.0)

    def test_security_risk_and_all_csv_bom_exports(self) -> None:
        now = datetime.now(timezone.utc)
        self.db.add_all([
            Alert(
                id="sec-a1",
                alert_type="FORCED_ENTRY",
                description="Cạy cửa Vault",
                location="Vault B2",
                door_id=self.door_vault.id,
                door_name=self.door_vault.name,
                severity="CRITICAL",
                priority="P1",
                category="PHYSICAL_SECURITY",
                status="RESOLVED",
                resolution_code="CONFIRMED_THREAT",
                timestamp=now,
            ),
            AccessLog(
                id="sec-lg1",
                log_number=21,
                timestamp=now,
                employee_id="EMP-0002",
                user_name="Nguyen Van A",
                department="Engineering",
                door_id=self.door_vault.id,
                door_name=self.door_vault.name,
                result="SPOOF_ATTEMPT",
                confidence=35.0,
                liveness_passed=False,
            ),
        ])
        self.db.commit()

        risk_resp = self.client.get("/api/v1/reports/security-risk?range_type=7days")
        self.assertEqual(risk_resp.status_code, 200, risk_resp.text)
        risk = risk_resp.json()
        self.assertEqual(risk["summary"]["forced_entries"], 1)
        self.assertEqual(risk["summary"]["spoof_attempts"], 1)
        self.assertEqual(risk["top_risk_doors"][0]["door_name"], "Cửa Kho Vault")
        self.assertGreaterEqual(risk["top_risk_doors"][0]["risk_score"], 10)
        self.assertEqual(risk["alerts_by_category"][0]["category"], "PHYSICAL_SECURITY")

        # Verify all 5 CSV exports return HTTP 200 and UTF-8 BOM
        export_urls = [
            "/api/v1/reports/export?range_type=7days",
            "/api/v1/reports/attendance/export",
            "/api/v1/reports/attendance/summary/export",
            "/api/v1/reports/security-risk/export?range_type=7days",
            "/api/v1/reports/sla-compliance/export?range_type=7days",
        ]
        for url in export_urls:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"Export failed for {url}: {r.text}")
            self.assertTrue(r.content.startswith(b"\xef\xbb\xbf"), f"Missing UTF-8 BOM on {url}")

        # Verify SOC posture, anomaly insights & recommendations are present
        self.assertIn("security_posture", risk)
        self.assertLess(risk["security_posture"]["score"], 100)
        self.assertIn("anomaly_insights", risk)
        self.assertEqual(len(risk["anomaly_insights"]["spoofing_events"]), 1)
        self.assertGreaterEqual(len(risk["recommendations"]), 1)
        self.assertEqual(len(risk["risk_trend_by_hour"]), 12)

    def test_enterprise_hr_policy_adjustments_matrix_and_soc_anomalies(self) -> None:
        now_vn = datetime.now(VN_TZ)
        # Configure grace_minutes=15 and verify 08:40 arrives ON_TIME under updated policy
        p_resp = self.client.put("/api/v1/reports/attendance/policy", json={"grace_minutes": 15})
        self.assertEqual(p_resp.status_code, 200, p_resp.text)
        self.assertEqual(p_resp.json()["grace_minutes"], 15)

        work_day = dt_date(2026, 11, 26)
        t_in = datetime(2026, 11, 26, 8, 40, 0, tzinfo=VN_TZ)
        t_out = datetime(2026, 11, 26, 17, 30, 0, tzinfo=VN_TZ)
        self.db.add_all([
            AccessLog(id="hr-1", log_number=101, timestamp=t_in.astimezone(timezone.utc), employee_id="EMP-0002", door_id=self.door_vault.id, door_name="Cửa Kho Vault", result="GRANTED", confidence=97.0),
            AccessLog(id="hr-2", log_number=102, timestamp=t_out.astimezone(timezone.utc), employee_id="EMP-0002", door_id=self.door_vault.id, door_name="Cửa Kho Vault", result="GRANTED", confidence=96.0),
        ])
        # Also simulate an offline camera & 3 repeated denied attempts + after-hours Vault log for SOC anomaly radar
        self.cam_vault.status = "Offline"
        night_ts = now_vn.replace(hour=23, minute=15, second=0, microsecond=0).astimezone(timezone.utc)
        for idx in range(3):
            self.db.add(
                AccessLog(
                    id=f"bf-{idx}",
                    log_number=200 + idx,
                    timestamp=night_ts,
                    employee_id="EMP-0002",
                    user_name="Nguyen Van A",
                    department="Engineering",
                    door_id=self.door_vault.id,
                    door_name=self.door_vault.name,
                    result="UNAUTHORIZED",
                    confidence=85.0,
                )
            )
        self.db.commit()

        d_resp = self.client.get("/api/v1/reports/attendance?date=2026-11-26")
        self.assertEqual(d_resp.status_code, 200)
        emp2 = next(r for r in d_resp.json()["records"] if r["employee_id"] == "EMP-0002")
        self.assertEqual(emp2["status"], "ON_TIME")
        self.assertEqual(emp2["work_credit"], 1.0)
        self.assertLess(emp2["net_working_hours"], emp2["working_hours"])  # lunch break deducted

        # Employee punch timeline + HR leave adjustment on absent day 2026-11-27
        tl = self.client.get("/api/v1/reports/attendance/employee/EMP-0002?date=2026-11-26")
        self.assertEqual(tl.status_code, 200)
        self.assertEqual(len(tl.json()["punches"]), 2)

        adj = self.client.post(
            "/api/v1/reports/attendance/adjustments",
            json={
                "employee_id": "EMP-0002",
                "work_date": "2026-11-27",
                "adjustment_type": "LEAVE_PAID",
                "work_credit_override": 1.0,
                "reason": "Nghỉ phép năm đã duyệt",
            },
        )
        self.assertEqual(adj.status_code, 200, adj.text)
        adj_id = adj.json()["id"]

        # Monthly matrix D1..D30 & matrix BOM CSV export
        mx = self.client.get("/api/v1/reports/attendance/matrix?month=2026-11")
        self.assertEqual(mx.status_code, 200, mx.text)
        self.assertEqual(mx.json()["days_in_month"], 30)
        emp2_mx = next(r for r in mx.json()["rows"] if r["employee_id"] == "EMP-0002")
        cell_27 = next(c for c in emp2_mx["cells"] if c["day"] == 27)
        self.assertEqual(cell_27["code"], "P")

        mx_csv = self.client.get("/api/v1/reports/attendance/matrix/export?month=2026-11")
        self.assertEqual(mx_csv.status_code, 200)
        self.assertTrue(mx_csv.content.startswith(b"\xef\xbb\xbf"))

        # Clean up adjustment
        del_resp = self.client.delete(f"/api/v1/reports/attendance/adjustments/{adj_id}")
        self.assertEqual(del_resp.status_code, 200)

        # Verify SOC anomaly insights detect after-hours, brute-force >= 3 & offline camera blind spot
        soc = self.client.get("/api/v1/reports/security-risk?range_type=today").json()
        self.assertGreaterEqual(soc["summary"]["after_hours_events"], 3)
        self.assertGreaterEqual(soc["summary"]["brute_force_count"], 1)
        self.assertEqual(soc["summary"]["hardware_offline_count"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
