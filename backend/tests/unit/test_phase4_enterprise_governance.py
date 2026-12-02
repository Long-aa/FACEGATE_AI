"""
Phase 4 Automated Tests:
- Multi-Site & Security Zone Hierarchy CRUD, Door assignment, Site Summary & Zone-based P1/P2 elevation
- Privacy Snapshot Retention Cleanup (expired files + closed alert snapshot_url scrub) & Admin Retention APIs
- Tamper-Evident Signed Audit Export (/audit/export headers, /audit/export-signed, /audit/verify-signature)
- Prometheus /metrics exposition, /system-logs/diagnostics, and P1-P4 SLA Compliance JSON/CSV Reports
- RBAC enforcement (403 for STAFF role on Admin governance endpoints)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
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
from app.models.audit import AuditLog  # noqa: E402
from app.models.camera import Camera  # noqa: E402
from app.models.door import Door  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.alert_engine import (  # noqa: E402
    classify_incident,
    create_or_correlate_incident,
    ensure_default_policies,
    ensure_phase2_alert_schema,
    ensure_phase4_enterprise_schema,
)
from app.services.retention_service import purge_expired_snapshots  # noqa: E402


class Phase4EnterpriseGovernanceTests(unittest.TestCase):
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
            id="user-admin-p4",
            employee_id="EMP-P4-ADMIN",
            email="admin-p4@facegate.ai",
            full_name="Admin Phase4",
            role="ADMIN",
            status="ACTIVE",
            is_deleted=False,
        )
        self.staff_user = User(
            id="user-staff-p4",
            employee_id="EMP-P4-STAFF",
            email="staff-p4@facegate.ai",
            full_name="Staff Phase4",
            role="STAFF",
            status="ACTIVE",
            is_deleted=False,
        )
        self.std_door = Door(
            id="door-std-p4",
            door_code="DOOR-STD-01",
            name="Cửa sảnh tiêu chuẩn",
            location="Tầng 1",
            door_type="entrance",
            status="Online",
            lock_status="Locked",
            unlock_duration=5,
            is_deleted=False,
        )
        self.vault_door = Door(
            id="door-vault-p4",
            door_code="DOOR-VLT-01",
            name="Cửa kho dữ liệu",
            location="Tầng hầm B2",
            door_type="entrance",
            status="Online",
            lock_status="Locked",
            unlock_duration=3,
            is_deleted=False,
        )
        self.cam = Camera(
            id="cam-p4",
            camera_code="CAM-P4-01",
            name="Camera Vault B2",
            location="Tầng hầm B2",
            door_id="door-vault-p4",
            ip_address="127.0.0.1",
            port=554,
            status="Online",
            is_deleted=False,
        )
        self.db.add_all([self.admin_user, self.staff_user, self.std_door, self.vault_door, self.cam])
        self.db.commit()

        self.current_actor = self.admin_user

        def _override_get_db():
            session = self.SessionLocal()
            try:
                yield session
            finally:
                session.close()

        backend_app.dependency_overrides[get_db] = _override_get_db
        backend_app.dependency_overrides[get_current_user] = lambda: self.current_actor
        backend_app.dependency_overrides[get_current_user_or_service] = lambda: self.current_actor
        self.client = TestClient(backend_app)

    def tearDown(self) -> None:
        backend_app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def test_multisite_zone_hierarchy_and_vault_alert_elevation(self) -> None:
        # 1. Create Site
        site_resp = self.client.post("/api/v1/sites", json={"code": "HQ-HN", "name": "Trụ sở Hà Nội", "address": "Cầu Giấy"})
        self.assertEqual(site_resp.status_code, 201, site_resp.text)
        site = site_resp.json()
        self.assertEqual(site["code"], "HQ-HN")

        # 2. Create STANDARD and VAULT zones
        z_std_resp = self.client.post(
            "/api/v1/sites/zones",
            json={"site_id": site["id"], "code": "Z-LOBBY", "name": "Sảnh đón tiếp", "security_level": "STANDARD"},
        )
        z_vlt_resp = self.client.post(
            "/api/v1/sites/zones",
            json={"site_id": site["id"], "code": "Z-VAULT", "name": "Kho lõi Server", "security_level": "VAULT"},
        )
        self.assertEqual(z_std_resp.status_code, 201, z_std_resp.text)
        self.assertEqual(z_vlt_resp.status_code, 201, z_vlt_resp.text)
        z_std_id = z_std_resp.json()["id"]
        z_vlt_id = z_vlt_resp.json()["id"]

        # 3. Assign doors to respective zones
        a1 = self.client.post(f"/api/v1/sites/zones/{z_std_id}/assign-door/{self.std_door.id}")
        a2 = self.client.post(f"/api/v1/sites/zones/{z_vlt_id}/assign-door/{self.vault_door.id}")
        self.assertEqual(a1.status_code, 200, a1.text)
        self.assertEqual(a2.status_code, 200, a2.text)

        # 4. Reload doors and verify VAULT zone elevates alerts automatically
        self.db.expire_all()
        std_door_db = self.db.query(Door).filter(Door.id == self.std_door.id).first()
        vault_door_db = self.db.query(Door).filter(Door.id == self.vault_door.id).first()
        self.assertIsNotNone(vault_door_db.zone)
        self.assertEqual(vault_door_db.zone.security_level, "VAULT")

        self.assertEqual(classify_incident("UNKNOWN", door=std_door_db)[0], "P3")
        self.assertEqual(classify_incident("UNKNOWN", door=vault_door_db)[0], "P2")
        self.assertEqual(classify_incident("UNAUTHORIZED", door=vault_door_db)[0], "P1")

        # Create real correlated incident in VAULT zone
        vault_alert, created, _ = create_or_correlate_incident(
            self.db,
            event_code="UNAUTHORIZED",
            alert_type="UNAUTHORIZED",
            description="Xâm nhập khu vực Vault",
            location="Tầng hầm B2",
            door=vault_door_db,
            camera_id=self.cam.id,
            camera_name=self.cam.name,
        )
        self.db.commit()
        self.assertTrue(created)
        self.assertEqual(vault_alert.priority, "P1")

        # 5. Verify Site Summary reflects doors, zones, cameras, and open alert
        summary_resp = self.client.get(f"/api/v1/sites/{site['id']}/summary")
        self.assertEqual(summary_resp.status_code, 200, summary_resp.text)
        summary = summary_resp.json()
        self.assertEqual(summary["zone_count"], 2)
        self.assertEqual(summary["door_count"], 2)
        self.assertGreaterEqual(summary["open_alerts"], 1)

    def test_privacy_snapshot_retention_cleanup_and_endpoints(self) -> None:
        now = datetime.now(timezone.utc)
        old_ts = now - timedelta(days=20)
        recent_ts = now - timedelta(days=1)

        with tempfile.TemporaryDirectory() as tmp_root:
            snap_dir = Path(tmp_root)
            old_day_dir = snap_dir / (old_ts.strftime("%Y-%m-%d"))
            new_day_dir = snap_dir / (recent_ts.strftime("%Y-%m-%d"))
            old_day_dir.mkdir(parents=True, exist_ok=True)
            new_day_dir.mkdir(parents=True, exist_ok=True)

            expired_file = old_day_dir / "expired.jpg"
            recent_file = new_day_dir / "recent.jpg"
            expired_file.write_bytes(b"old-jpeg-data")
            recent_file.write_bytes(b"fresh-jpeg-data")

            old_epoch = old_ts.timestamp()
            os.utime(expired_file, (old_epoch, old_epoch))

            # Closed old alert should get snapshot_url cleared; open old alert stays preserved
            closed_old_alert = Alert(
                id="alert-ret-closed",
                alert_type="UNKNOWN",
                description="Old closed",
                location="Cửa sảnh",
                door_id=self.std_door.id,
                severity="WARNING",
                priority="P3",
                status="RESOLVED",
                snapshot_url="/static/snapshots/old/expired.jpg",
                timestamp=old_ts,
            )
            open_old_alert = Alert(
                id="alert-ret-open",
                alert_type="FORCED_ENTRY",
                description="Old open critical",
                location="Vault",
                door_id=self.vault_door.id,
                severity="CRITICAL",
                priority="P1",
                status="OPEN",
                snapshot_url="/static/snapshots/old/keep_evidence.jpg",
                timestamp=old_ts,
            )
            self.db.add_all([closed_old_alert, open_old_alert])
            self.db.commit()

            result = purge_expired_snapshots(self.db, retention_days=7, now=now, snapshots_dir=snap_dir)
            self.assertEqual(result["deleted_files"], 1)
            self.assertEqual(result["cleared_alert_records"], 1)
            self.assertFalse(expired_file.exists())
            self.assertTrue(recent_file.exists())

            self.db.expire_all()
            self.assertIsNone(self.db.query(Alert).filter(Alert.id == "alert-ret-closed").first().snapshot_url)
            self.assertIsNotNone(self.db.query(Alert).filter(Alert.id == "alert-ret-open").first().snapshot_url)

        # Admin Retention Stats & Manual Run HTTP endpoints
        stats_resp = self.client.get("/api/v1/system-logs/retention/stats")
        self.assertEqual(stats_resp.status_code, 200, stats_resp.text)
        self.assertIn("retention_days", stats_resp.json())
        self.assertIn("storage", stats_resp.json())

        run_resp = self.client.post("/api/v1/system-logs/retention/run?retention_days=30")
        self.assertEqual(run_resp.status_code, 200, run_resp.text)
        self.assertEqual(run_resp.json()["retention_days"], 30)

    def test_tamper_evident_signed_audit_export_and_verification(self) -> None:
        self.db.add(
            AuditLog(
                action="TEST_SECURITY_POLICY_UPDATE",
                user_id=self.admin_user.id,
                user_name=self.admin_user.full_name,
                entity_type="settings",
                entity_id="sla.p1",
                details={"ack_seconds": 30},
            )
        )
        self.db.commit()

        # 1. CSV export must contain SHA256 and HMAC headers
        csv_resp = self.client.get("/api/v1/audit/export")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertTrue(csv_resp.headers.get("X-Audit-Sha256"))
        self.assertTrue(csv_resp.headers.get("X-Audit-Signature-Hmac"))

        # 2. Signed JSON bundle export + valid verification
        signed_resp = self.client.get("/api/v1/audit/export-signed")
        self.assertEqual(signed_resp.status_code, 200, signed_resp.text)
        bundle = signed_resp.json()
        self.assertEqual(bundle["algorithm"], "HMAC-SHA256")
        self.assertGreaterEqual(bundle["record_count"], 1)

        verify_ok = self.client.post(
            "/api/v1/audit/verify-signature",
            json={
                "records": bundle["records"],
                "exported_at": bundle["exported_at"],
                "signature_hmac_sha256": bundle["signature_hmac_sha256"],
            },
        )
        self.assertEqual(verify_ok.status_code, 200, verify_ok.text)
        self.assertTrue(verify_ok.json()["valid"])

        # 3. Tamper one record and confirm HMAC check fails
        tampered_records = [dict(r) for r in bundle["records"]]
        tampered_records[0]["action"] = "TAMPERED_ACTION"
        verify_tampered = self.client.post(
            "/api/v1/audit/verify-signature",
            json={
                "records": tampered_records,
                "exported_at": bundle["exported_at"],
                "signature_hmac_sha256": bundle["signature_hmac_sha256"],
            },
        )
        self.assertEqual(verify_tampered.status_code, 200)
        self.assertFalse(verify_tampered.json()["valid"])

    def test_prometheus_metrics_diagnostics_and_sla_compliance_reports(self) -> None:
        now = datetime.now(timezone.utc)
        # Seed 2 closed alerts: one compliant P1, one breached P2 + 1 open P3
        a1 = Alert(
            id="sla-p1-ok",
            alert_type="FORCED_ENTRY",
            description="P1 compliant",
            location="Vault",
            severity="CRITICAL",
            priority="P1",
            status="RESOLVED",
            timestamp=now - timedelta(minutes=10),
            resolve_due_at=now + timedelta(minutes=5),
            resolved_at=now - timedelta(minutes=2),
            mtta_seconds=15,
            mttr_seconds=480,
            escalation_level=0,
        )
        a2 = Alert(
            id="sla-p2-breach",
            alert_type="CAMERA_OFFLINE",
            description="P2 breached",
            location="Gate 1",
            severity="WARNING",
            priority="P2",
            status="RESOLVED",
            timestamp=now - timedelta(hours=2),
            resolve_due_at=now - timedelta(hours=1),
            resolved_at=now - timedelta(minutes=10),
            mtta_seconds=90,
            mttr_seconds=6600,
            escalation_level=1,
        )
        a3 = Alert(
            id="sla-p3-open",
            alert_type="UNKNOWN",
            description="P3 still open",
            location="Lobby",
            severity="WARNING",
            priority="P3",
            status="OPEN",
            timestamp=now - timedelta(minutes=5),
        )
        self.db.add_all([a1, a2, a3])
        self.db.commit()

        # 1. SLA Compliance JSON report (1 compliant / 2 closed = 50.0%)
        sla_resp = self.client.get("/api/v1/reports/sla-compliance?range_type=all")
        self.assertEqual(sla_resp.status_code, 200, sla_resp.text)
        sla = sla_resp.json()
        self.assertEqual(sla["total_incidents"], 3)
        self.assertEqual(sla["total_resolved"], 2)
        self.assertEqual(sla["overall_compliance_rate"], 50.0)
        self.assertEqual(len(sla["tiers"]), 4)

        # 2. SLA Compliance CSV export
        csv_resp = self.client.get("/api/v1/reports/sla-compliance/export?range_type=all")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("SLA", csv_resp.text)

        # 3. Diagnostics endpoint
        diag_resp = self.client.get("/api/v1/system-logs/diagnostics")
        self.assertEqual(diag_resp.status_code, 200, diag_resp.text)
        diag = diag_resp.json()
        self.assertEqual(diag["metrics"]["active_unresolved_alerts"], 1)
        self.assertIn("retention_days", diag["metrics"])

        # 4. Prometheus /metrics endpoint
        metrics_resp = self.client.get("/metrics")
        self.assertEqual(metrics_resp.status_code, 200)
        body = metrics_resp.text
        self.assertIn("facegate_alerts_open", body)
        self.assertIn("facegate_sites_total", body)
        self.assertIn("facegate_zones_total", body)
        self.assertIn("facegate_http_requests_total", body)

    def test_rbac_blocks_non_admin_governance_actions(self) -> None:
        self.current_actor = self.staff_user
        r1 = self.client.post("/api/v1/sites", json={"code": "SEC-1", "name": "Unauthorized Site"})
        r2 = self.client.get("/api/v1/audit/export-signed")
        r3 = self.client.post("/api/v1/system-logs/retention/run")
        self.assertEqual(r1.status_code, 403)
        self.assertEqual(r2.status_code, 403)
        self.assertEqual(r3.status_code, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
