-- ============================================================
-- Migration 006: Phase 2 Alert Incident Engine, SLA P1-P4,
--                Alert Timelines & Escalation Policies
-- ============================================================

-- 1. Extend alerts table with SLA, priority, correlation & metrics columns
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS priority VARCHAR(10) NOT NULL DEFAULT 'P3';
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS category VARCHAR(50) NOT NULL DEFAULT 'ACCESS_VIOLATION';
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS access_log_id VARCHAR(36) REFERENCES access_logs(id) ON DELETE SET NULL;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS occurrence_count INTEGER NOT NULL DEFAULT 1;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS assigned_to_id VARCHAR(36);
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS assigned_to VARCHAR(100);
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS ack_due_at TIMESTAMPTZ;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS resolve_due_at TIMESTAMPTZ;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS escalation_level INTEGER NOT NULL DEFAULT 0;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS escalated_at TIMESTAMPTZ;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS resolution_code VARCHAR(50);
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS resolution_note TEXT;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS mtta_seconds INTEGER;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS mttr_seconds INTEGER;

CREATE INDEX IF NOT EXISTS idx_alerts_priority_status ON alerts(priority, status, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_ack_due ON alerts(ack_due_at) WHERE status NOT IN ('RESOLVED', 'FALSE_POSITIVE');
CREATE INDEX IF NOT EXISTS idx_alerts_resolve_due ON alerts(resolve_due_at) WHERE status NOT IN ('RESOLVED', 'FALSE_POSITIVE');
CREATE INDEX IF NOT EXISTS idx_alerts_category ON alerts(category);

-- 2. Alert Timelines table (full incident audit trail)
CREATE TABLE IF NOT EXISTS alert_timelines (
    id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    alert_id VARCHAR(36) NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    event_type VARCHAR(50) NOT NULL,
    actor_id VARCHAR(36),
    actor_name VARCHAR(100),
    message TEXT NOT NULL,
    metadata JSONB,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_alert_timelines_alert_created ON alert_timelines(alert_id, created_at ASC);

-- 3. Escalation Policies table (configurable SLA per P1-P4 priority)
CREATE TABLE IF NOT EXISTS escalation_policies (
    id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    priority VARCHAR(10) UNIQUE NOT NULL,
    name VARCHAR(100) NOT NULL,
    ack_sla_seconds INTEGER NOT NULL,
    resolve_sla_seconds INTEGER NOT NULL,
    escalate_l1_role VARCHAR(50) NOT NULL DEFAULT 'SECURITY',
    escalate_l2_role VARCHAR(50) NOT NULL DEFAULT 'ADMIN',
    channels JSONB NOT NULL DEFAULT '["WEBSOCKET","IN_APP"]'::jsonb,
    playbook_steps JSONB NOT NULL DEFAULT '[]'::jsonb,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

-- 4. Backfill existing alerts priority/category/last_seen_at safely
UPDATE alerts
SET
    priority = CASE
        WHEN severity = 'CRITICAL' OR alert_type ILIKE '%Forced%' OR alert_type ILIKE '%phá khóa%' OR alert_type ILIKE '%Spoof%' OR alert_type ILIKE '%giả mạo%' THEN 'P1'
        WHEN alert_type ILIKE '%Held%' OR alert_type ILIKE '%Giữ cửa%' OR alert_type ILIKE '%Không có quyền%' OR alert_type ILIKE '%UNAUTHORIZED%' OR alert_type ILIKE '%Camera%' THEN 'P2'
        WHEN severity = 'INFO' OR alert_type ILIKE '%LOW_CONFIDENCE%' OR alert_type ILIKE '%MANUAL_VERIFY%' THEN 'P4'
        ELSE 'P3'
    END,
    category = CASE
        WHEN alert_type ILIKE '%Door%' OR alert_type ILIKE '%phá khóa%' OR alert_type ILIKE '%Giữ cửa%' OR alert_type ILIKE '%Forced%' OR alert_type ILIKE '%Held%' THEN 'PHYSICAL_SECURITY'
        WHEN alert_type ILIKE '%Spoof%' OR alert_type ILIKE '%giả mạo%' THEN 'BIOMETRIC_SPOOF'
        WHEN alert_type ILIKE '%Camera%' THEN 'DEVICE_HEALTH'
        ELSE 'ACCESS_VIOLATION'
    END,
    last_seen_at = COALESCE(last_seen_at, timestamp, created_at)
WHERE priority = 'P3'
  AND (
      severity IN ('CRITICAL', 'INFO')
      OR alert_type ILIKE '%Forced%'
      OR alert_type ILIKE '%phá khóa%'
      OR alert_type ILIKE '%Held%'
      OR alert_type ILIKE '%Giữ cửa%'
      OR alert_type ILIKE '%Không có quyền%'
      OR alert_type ILIKE '%UNAUTHORIZED%'
      OR alert_type ILIKE '%Camera%'
      OR alert_type ILIKE '%Spoof%'
      OR alert_type ILIKE '%giả mạo%'
      OR category = 'ACCESS_VIOLATION'
  );
